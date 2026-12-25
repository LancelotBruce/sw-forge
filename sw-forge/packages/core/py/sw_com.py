"""SolidWorks COM 桥（按 SW2024 真机校准过的形态）。

2026-11-16 在 SW2024 SP0.1（`功能牌1 - 副本.SLDPRT`）上实测：
- `GetTitle` / `GetPathName` / `GetType` / `GetFeatureCount` / `FirstFeature` /
  `Feature.Name` / `Feature.GetTypeName2` / `Feature.GetNextFeature` **都是属性式访问**，
  加括号会报“找不到成员”；
- 材料读取用 `IModelDoc2.MaterialUserName` / `MaterialIdName`（属性）；
- 材料写入用 `IPartDoc.SetMaterialPropertyName2(ConfigName, Database, Name)`（方法）；

2026-11-18 增加建模（新建零件 / 草图 / 拉伸 / 切除），同样在真机上逐条校准过，
那批结论写在文件末尾「建模」那一节的注释里。

设计约束：
- 只连接**已经运行**的 SolidWorks，绝不自己启动（`sw_new` 用的是 SW 自己的 NewDocument）；
- 不保存文档；改材料、建模都只改内存，是否保存由用户在 SW 里决定。
"""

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

    不写死单个路径：SW 可以装在任何盘符/目录（本机在
    D:\\solidworks2024\\SOLIDWORKS\\），写死会让 launch=true 永远报"找不到"。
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
            rf"{drive}\solidworks2024\SOLIDWORKS\SLDWORKS.exe",
            rf"{drive}\SW\SOLIDWORKS\SLDWORKS.exe",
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


# ---------------------------------------------------------------- M4：COM 批量标志
# 2026-12-21 依据 foggystar/Solidworks-MCP `scripts/sw_com.py` command_batch：
# 在持锁的同步 op 内把 ISldWorks.CommandInProgress 置 True，让 SW 合并连续
# COM 调用的宿主更新；写 op 另外暂停活动视图刷新（IModelView.EnableGraphicsUpdate
# = False），结束时恢复并重绘。任何异常都恢复并回读；恢复失败保留标记并报
# SW_COM_RESTORE_FAILED，禁止静默带病继续。超时是桥直接 kill 子进程，来不及走
# finally，所以设标志前先落 `logs/com-batch-active.json`；下一个子进程连接时
# 发现标记且原写入进程已死，就补做恢复并回读。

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
    "new", "open", "close", "dev_new", "dev_close", "save", "export", "mesh_import",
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


@contextlib.contextmanager
def command_batch(sw, doc=None, pause_graphics: bool = False, op: str = ""):
    """在已连接的 SW 代理上集中执行一段同步 COM 调用（M4）。

    - 外层已有 CommandInProgress=True（别的命令/对话框）时不碰，原样 yield。
    - 嵌套批量共用外层标志；`SW_FORGE_COM_BATCH=0` 可整段关闭。
    - 退出（含异常）恢复 CommandInProgress=False 并回读；失败抛
      `SW_COM_RESTORE_FAILED`，不自动重试。
    - `pause_graphics=True` 且给了 doc 时，只在写 op 期间暂停活动视图刷新，
      退出恢复并重绘；失败同样报恢复错误。
    """
    if sw is None or not com_batch_enabled():
        yield
        return
    if getattr(_com_batch_thread, "batch_application", None) is not None:
        yield
        return
    prior, ok = _read_command_flag(sw)
    if not ok or prior is not False:
        # 读不到或已有别的命令在跑：保持原状态，不抢标志。
        yield
        return
    if not _marker_write(sw, op):
        # 落不下恢复标记就不设标志，避免子进程被超时杀掉后留下无法追踪的 True。
        yield
        return
    _com_batch_thread.batch_application = sw
    view = None
    prior_gfx = None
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
        yield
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
            # 保留标记，让下一次连接/调用还能尝试恢复。
            raise SwError("SW_COM_RESTORE_FAILED：恢复批量状态失败：%s"
                          % "；".join(restore_errors))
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
        cm.__exit__(None, None, None)


def active_doc(sw):
    doc = sw.ActiveDoc
    if doc is None:
        raise SwError("SW 在运行，但当前没有打开的文档")
    return doc


def active_doc_or_none(sw):
    """`sw.ActiveDoc` 的空安全版：没有文档时给 None，不抛。

    用来做"激活成功了吗"的回读校验——这里要的是"有没有"，不是"必须有"。
    """
    try:
        return sw.ActiveDoc
    except Exception:  # noqa: BLE001
        return None


def doc_config(doc) -> str:
    """活动配置名；工程图没有模型配置，退回当前图纸名作稳定身份。

    工程图的 ConfigurationManager.ActiveConfiguration 在 SW2024 下为空，
    旧实现返回 ""，导致 doc_guard 的 M3 身份校验把 save 等写操作误拦成
    SW_DOCUMENT_STATE_UNAVAILABLE。工程图按当前图纸名 `图纸:<name>`
    作为 configuration 身份，换图纸会触发身份不一致，语义同样成立。
    """
    try:
        cfg = str(doc.ConfigurationManager.ActiveConfiguration.Name)
        if cfg:
            return cfg
    except Exception:  # noqa: BLE001
        pass
    try:
        if _doc_type(doc) == SW_DOC_DRAWING:
            sheet = _value(doc, "GetCurrentSheet")
            name = str(_value(sheet, "GetName") or "")
            if name:
                return "图纸:%s" % name
    except Exception:  # noqa: BLE001
        pass
    return ""


# swSetValueInConfiguration_e（不是从 0 开始的连续值）
SW_SET_THIS_CONFIG = 1
SW_SET_ALL_CONFIGS = 2
SW_SET_SPECIFIC_CONFIG = 3


def doc_configs(doc) -> list[str]:
    """按模型里的顺序返回全部配置名；失败返回空列表。"""
    try:
        names = _value(doc, "GetConfigurationNames") or []
        return [str(n) for n in names]
    except Exception:  # noqa: BLE001
        return []


def config_variant(name: str):
    """构造 SetSystemValue3 / SetSuppression2 需要的单配置 BSTR 数组。"""
    if pythoncom is None or VARIANT is None:
        raise SwError("COM_ERROR：缺少 pywin32，无法构造配置数组")
    try:
        return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [str(name)])
    except Exception as exc:  # noqa: BLE001
        raise SwError("COM_ERROR：构造配置数组失败（%s）" % exc) from exc


def read_dim_config_si(dim, config_name: str = "", active_name: str = "") -> float:
    """读指定配置的尺寸系统值（米/弧度）。

    多配置下必须按配置名走 IDimension.GetSystemValue2；只读 SystemValue
    读到的是活动配置。SW2024 SP0.1 若 GetSystemValue2 对活动配置返回空，
    再退回 SystemValue（只在配置名确实是活动配置时退回，避免读错配置）。
    """
    if config_name:
        try:
            val = _value(dim, "GetSystemValue2", config_name)
            if val is not None:
                return float(val)
        except Exception:  # noqa: BLE001
            pass
        if active_name and config_name == active_name:
            return float(_value(dim, "SystemValue"))
        raise SwError(
            "READ_DIM_FAILED：读不到配置 %s 的尺寸值（GetSystemValue2 返回空）"
            % config_name
        )
    return float(_value(dim, "SystemValue"))


def write_dim_config_si(
    dim,
    value_si: float,
    config_name: str = "",
    which: int | None = None,
    config_names=None,
):
    """写尺寸系统值。给了 config_name 就按该配置 SET_SPECIFIC_CONFIG 写。

    SW2024 SP0.1 实测：SetSystemValue3(..., SET_ALL_CONFIGS=2, None) 对非活动
    配置会静默读回 0；逐配置 SET_SPECIFIC_CONFIG=3 写入/回读稳定（Q9/Q13）。
    """
    if config_name:
        return dim.SetSystemValue3(
            float(value_si), SW_SET_SPECIFIC_CONFIG, config_variant(config_name)
        )
    return dim.SetSystemValue3(
        float(value_si),
        SW_SET_THIS_CONFIG if which is None else which,
        config_names,
    )


def sw_process_id(sw) -> int | None:
    """当前 COM 连接对应的 SLDWORKS.exe 进程 PID（ISldWorks.GetProcessID）。

    和按进程名抓第一个的 `_sldworks_pid()` 不同：这里问的是 COM 实际连上的那个
    实例，多开 SolidWorks 时不会把别的实例 PID 当成自己。读不到返回 None。
    """
    try:
        return int(_value(sw, "GetProcessID"))
    except Exception:  # noqa: BLE001
        return None


def doc_update_stamp(doc) -> int | None:
    """文档更新戳（IModelDoc2.GetUpdateStamp）。每次模型更新会变，读不到返回 None。"""
    try:
        return int(_value(doc, "GetUpdateStamp"))
    except Exception:  # noqa: BLE001
        return None


def get_status() -> SwStatus:
    try:
        sw = connect()
        pid = sw_process_id(sw)
        extra = {"processId": pid} if pid is not None else {}
        doc = sw.ActiveDoc
        if doc is None:
            return SwStatus(running=True, error="SW 在运行，但当前没有打开的文档", extra=extra)
        doc_type = int(_value(doc, "GetType"))
        info = {
            "title": str(_value(doc, "GetTitle")),
            "path": str(_value(doc, "GetPathName")),
            "type": DOC_TYPE_NAMES.get(doc_type, f"未知({doc_type})"),
            "typeId": doc_type,
            "configuration": doc_config(doc),
            "processId": pid,
            "updateStamp": doc_update_stamp(doc),
        }
        return SwStatus(running=True, document=info, extra=extra)
    except SwError as exc:
        return SwStatus(running=False, error=str(exc))
    except Exception as exc:  # noqa: BLE001
        return SwStatus(running=True, error=f"读取活动文档失败：{type(exc).__name__}: {exc}")


def list_features(doc, limit: int = 200) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    feat = _value(doc, "FirstFeature")
    guard = 0
    while feat is not None and guard < limit:
        guard += 1
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            name = "?"
        try:
            type_name = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            type_name = "?"
        # 2026-12-21：压缩状态随树一起回读。IsSuppressed 在 pywin32 下是
        # 属性式 bool（加括号会 TypeError）；读不到就给 None，不拿 False 冒充。
        try:
            suppressed = bool(_value(feat, "IsSuppressed"))
        except Exception:  # noqa: BLE001
            try:
                raw = _value(feat, "IsSuppressed2", 1, None)
                if isinstance(raw, (tuple, list)):
                    suppressed = bool(raw[0]) if raw else None
                else:
                    suppressed = bool(raw)
            except Exception:  # noqa: BLE001
                suppressed = None
        features.append({"name": name, "type": type_name, "suppressed": suppressed})
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return features


def needs_rebuild(doc) -> Any:
    """文档是否需要重建（True/False）；读不到返回 None，调用方别把 None 当 False。"""
    try:
        return bool(_value(doc.Extension, "NeedsRebuild2"))
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(_value(doc, "GetRebuildFlag"))
    except Exception:  # noqa: BLE001
        return None


def _feature_error_one(feat):
    """读一个特征的 GetErrorCode2；返回 (code, is_warning, err)。"""
    try:
        raw = _value(feat, "GetErrorCode2", False)
        if isinstance(raw, (tuple, list)):
            code = int(raw[0]) if raw else 0
            is_warn = bool(raw[1]) if len(raw) > 1 else False
        else:
            code = int(getattr(raw, "value", raw) or 0)
            is_warn = False
        return code, is_warn, ""
    except Exception:  # noqa: BLE001
        pass
    try:
        flag = _byref_bool()
        raw = feat.GetErrorCode2(flag)
        code = int(raw[0]) if isinstance(raw, (tuple, list)) else int(raw or 0)
        return code, bool(getattr(flag, "value", False)), ""
    except Exception as exc:  # noqa: BLE001
        return None, False, "%s: %s" % (type(exc).__name__, exc)


def feature_errors(doc, limit: int = 1000) -> dict[str, Any]:
    """逐特征读 GetErrorCode2，返回错误/警告清单；扫描失败时 ok=False。

    GetErrorCode2 需要 ByRef IsWarning；gen_py 在纯值/ByRef 两种绑定下行为不同，
    这里先试普通调用再试 ByRef。压缩特征不参与错误判定。
    """
    errors, warnings = [], []
    try:
        feat = _value(doc, "FirstFeature")
        guard = 0
        while feat is not None and guard < limit:
            guard += 1
            try:
                name = str(_value(feat, "Name"))
            except Exception:  # noqa: BLE001
                name = "?"
            try:
                type_name = str(_value(feat, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                type_name = "?"
            try:
                suppressed = bool(_value(feat, "IsSuppressed"))
            except Exception:  # noqa: BLE001
                suppressed = False
            if not suppressed:
                code, is_warn, err = _feature_error_one(feat)
                if err:
                    return {"ok": False, "errors": errors, "warnings": warnings,
                            "error": "%s: %s" % (name, err)}
                if code:
                    row = {"name": name, "type": type_name, "code": int(code)}
                    (warnings if is_warn else errors).append(row)
            try:
                feat = _value(feat, "GetNextFeature")
            except Exception:  # noqa: BLE001
                break
        return {"ok": True, "errors": errors, "warnings": warnings, "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": errors, "warnings": warnings,
                "error": "%s: %s" % (type(exc).__name__, exc)}


def read_material(doc) -> dict[str, Any]:
    """材料名与材料库标识（空字符串表示未指定材料）。"""
    material = ""
    material_id = ""
    try:
        material = str(_value(doc, "MaterialUserName"))
    except Exception:  # noqa: BLE001
        pass
    try:
        material_id = str(_value(doc, "MaterialIdName"))
    except Exception:  # noqa: BLE001
        pass
    # 写材料后 MaterialUserName 可能不刷新，但 MaterialIdName 会立刻变成
    # "库名|材料名|序号"，以它为准补出材料名。
    # 2026-12-21：刚赋完材料时 MaterialUserName 会回一个怪值 "texture"（前端盖 v1
    # 收尾实测：material.after 显示 texture，而 materialIdAfter 是
    # "solidworks materials|灰铸铁|12"、密度 7200 都对）。这种占位值按"未刷新"处理，
    # 别让它盖掉 MaterialIdName 里的真名。
    if material.strip().lower() in ("texture", "<default>", "default", "none"):
        material = ""
    if not material and material_id:
        parts = material_id.split("|")
        if len(parts) >= 2 and parts[1].strip():
            material = parts[1].strip()
    return {
        "material": material,
        "materialId": material_id,
        "config": doc_config(doc),
        "assigned": bool(material or material_id),
    }


def parse_material_names(path: str) -> list[str]:
    """解析 .sldmat 里的材料名（UTF-8/UTF-16 都能吃，ET 按 BOM/声明识别）。

    SW 材料库是 XML：材料条目通常是 ``<material name="...">``，个别版本把名字
    放在子元素 ``<name>``。两种都收，去重保序。
    """
    with open(path, "rb") as fh:
        data = fh.read()
    root = ET.fromstring(data)
    names: list[str] = []
    seen: set[str] = set()
    for mat in root.iter("material"):
        nm = (mat.get("name") or "").strip()
        if not nm:
            child = mat.find("name")
            if child is not None and child.text:
                nm = child.text.strip()
        if nm and nm not in seen:
            seen.add(nm)
            names.append(nm)
    return names


def suggest_material_names(requested: str, names: list[str], limit: int = 8) -> list[dict]:
    """材料名模糊匹配：子串包含优先，其次 difflib 相似度，再补牌号数字命中。

    中文牌号（45钢）和库内英文名（AISI 1045）字面相似度低，但数字 token 相同，
    所以额外用 ``\\d+`` 命中兜底，给出"牌号数字相近"的候选。
    """
    q = (requested or "").strip().lower()
    q_digits = set(re.findall(r"\d+", q))
    scored: list[tuple[float, str, str]] = []
    for n in names:
        nl = n.lower()
        score = 0.0
        reason = ""
        if q and q in nl:
            score = 0.9 + 0.1 * (len(q) / max(1, len(nl)))
            reason = "名称包含"
        else:
            ratio = difflib.SequenceMatcher(None, q, nl).ratio()
            if ratio < 0.5 and q_digits:
                n_digits = set(re.findall(r"\d+", nl))
                if q_digits & n_digits:
                    ratio = max(ratio, 0.55)
                    reason = "牌号数字相近"
            if ratio >= 0.45:
                score = ratio
                reason = "名称相似"
        if score > 0:
            scored.append((score, n, reason))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [{"name": n, "score": round(s, 3), "reason": r}
            for s, n, r in scored[:limit]]


def set_material(doc, material: str, database: str = "") -> dict[str, Any]:
    if not material or not material.strip():
        raise SwError("material 不能为空")
    before = read_material(doc)
    config = before["config"] or "默认"
    db = database or DEFAULT_MATERIAL_DB
    api_return = None
    try:
        api_return = _value(doc, "SetMaterialPropertyName2", config, db, material)
    except Exception as exc:  # noqa: BLE001
        raise SwError(
            f"写入材料失败：{type(exc).__name__}: {exc}；"
            f"参数=({config!r}, {db!r}, {material!r})"
        ) from exc
    after = read_material(doc)
    changed = after["material"] != before["material"]
    result: dict[str, Any] = {
        "before": before["material"],
        "after": after["material"],
        "materialIdBefore": before.get("materialId", ""),
        "materialIdAfter": after.get("materialId", ""),
        "requested": material,
        "database": db,
        "config": config,
        "apiReturn": api_return,
        "changed": changed,
    }
    # 静默失败（API 返回 False 或材料名没变）时，尽量给出可操作的诊断：
    # 库文件能解析就列相近名；外部库没加载时说明 SW2024 无直接加载 API。
    if not changed:
        db_path = db if os.path.isfile(db) else ""
        if db_path:
            try:
                names = parse_material_names(db_path)
                result["dbMaterialCount"] = len(names)
                result["nameInDb"] = material in names
                result["suggestions"] = suggest_material_names(material, names)
            except Exception as exc:  # noqa: BLE001
                result["dbParseError"] = f"{type(exc).__name__}: {exc}"
        result["hint"] = (
            "SetMaterialPropertyName2 未生效。常见原因：①材料名与库内不完全一致"
            "（全/半角、空格、牌号写法）；②外部 .sldmat 未加载——SW2024 没有可直接"
            "加载外部材料库的 API，需把库放进材料目录后重启 SW，或在"
            "「工具>选项>文件位置>材料数据库」添加后再指派。"
        )
    return result


# swUserPreferenceToggle_e（SW2024 swconst.tlb 实测，2026-12-13）。
# 全局显示开关：读旧值 → 改 → finally 还原，只影响显示、不碰模型几何。
VIEW_PREF_TOGGLES = {
    "axes": 4,
    "planes": 5,
    "origins": 6,
    "temp_axes": 7,
    "curves": 195,
    "sketches": 196,
}


def view_display_toggle(app, key: str, value: bool | None = None) -> bool:
    """读/写全局参考几何显示开关。value=None 只读；否则写入并回读。"""
    if key not in VIEW_PREF_TOGGLES:
        raise SwError(f"未知显示开关 {key!r}，可选：{sorted(VIEW_PREF_TOGGLES)}")
    pref = VIEW_PREF_TOGGLES[key]
    if value is None:
        return bool(_value(app, "GetUserPreferenceToggle", pref))
    _value(app, "SetUserPreferenceToggle", pref, bool(value))
    return bool(_value(app, "GetUserPreferenceToggle", pref))


def set_ref_geometry(app, hide: dict | None = None) -> dict[str, dict]:
    """批量设置参考几何显隐。hide={key: True隐藏/False显示}，返回每键 before/after。"""
    out: dict[str, dict] = {}
    for key, want in (hide or {}).items():
        if key not in VIEW_PREF_TOGGLES:
            continue
        before = view_display_toggle(app, key)
        after = view_display_toggle(app, key, bool(want)) if want is not None else before
        out[key] = {"before": before, "after": after}
    return out


def set_ref_geometry_doc(doc, hide: dict | None = None) -> dict[str, dict]:
    """文档级参考几何显示开关（和 app 级是**两套**）。

    2026-12-14 实测：全局 `app.GetUserPreferenceToggle(planes=5)` 已是 False，
    但同一文档 `doc.GetUserPreferenceToggle(5)` 仍是 True —— 只关全局的话
    `基准面1`/`基准轴1` 连名字一起留在截图上（手轮-键槽的等轴测图就是这样）。
    文档级写 False 立刻生效，且不改模型几何。
    """
    out: dict[str, dict] = {}
    for key, want in (hide or {}).items():
        if key not in VIEW_PREF_TOGGLES:
            continue
        pref = VIEW_PREF_TOGGLES[key]
        try:
            before = bool(_value(doc, "GetUserPreferenceToggle", pref))
        except Exception:  # noqa: BLE001
            continue
        try:
            _value(doc, "SetUserPreferenceToggle", pref, bool(want))
            after = bool(_value(doc, "GetUserPreferenceToggle", pref))
        except Exception:  # noqa: BLE001
            after = before
        out[key] = {"before": before, "after": after}
    return out


def restore_ref_geometry_doc(doc, old: dict | None) -> None:
    """按 set_ref_geometry_doc 记录还原（异常吞掉，别掩盖主流程）。"""
    for key, st in (old or {}).items():
        pref = VIEW_PREF_TOGGLES.get(key)
        if pref is None:
            continue
        try:
            _value(doc, "SetUserPreferenceToggle", pref, bool(st.get("before", True)))
        except Exception:  # noqa: BLE001
            pass


def restore_ref_geometry(app, old: dict | None) -> None:
    """按 set_ref_geometry 记录的 before 还原（异常吞掉，还原失败不应掩盖主流程）。"""
    for key, st in (old or {}).items():
        try:
            view_display_toggle(app, key, bool(st.get("before")))
        except Exception:  # noqa: BLE001
            pass


def sketch_lengths(doc, only_name: str = "") -> list[dict]:
    """枚举顶层草图（2D/3D），逐段求长度并求和（mm）。

    扫描路径的展开长度可直接用它核对：``FeatureManager.GetFeatures(True)`` 取顶层
    特征，草图特征 ``GetSpecificFeature2`` 得 ISketch，``GetSketchSegments`` 后
    每段 ``GetLength``。only_name 非空时只返回同名草图。
    """
    fm = _value(doc, "FeatureManager")
    feats = _value(fm, "GetFeatures", True) or []
    out: list[dict] = []
    for f in feats:
        try:
            fname = str(_value(f, "Name"))
            ftype = str(_value(f, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            continue
        if ftype not in ("ProfileFeature", "3DProfileFeature"):
            continue
        if only_name and fname != only_name:
            continue
        seg_count = 0
        total = 0.0
        seg_detail: list[dict] = []
        try:
            sketch = _value(f, "GetSpecificFeature2")
            segs = _value(sketch, "GetSketchSegments") or []
            for seg in segs:
                try:
                    # SW API 长度单位是米，对外统一成 mm
                    seg_len = float(_value(seg, "GetLength")) * 1000.0
                    total += seg_len
                    seg_count += 1
                    # 逐段端点也带上：轮廓被 SW 自动推理改形时，光看总长看不出来
                    try:
                        a = [round(float(v) * 1000.0, 3) for v in _value(seg, "GetStartPoint2")]
                        b = [round(float(v) * 1000.0, 3) for v in _value(seg, "GetEndPoint2")]
                    except Exception:  # noqa: BLE001
                        a = b = None
                    seg_detail.append({"len": round(seg_len, 3), "from": a, "to": b})
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            out.append({"name": fname, "type": ftype, "segments": 0,
                        "length_mm": None, "error": f"{type(exc).__name__}: {exc}"})
            continue
        out.append({"name": fname, "type": ftype, "segments": seg_count,
                    "segDetail": seg_detail,
                    "length_mm": round(total, 4)})
    return out


def rebuild(doc) -> bool | None:
    try:
        return bool(_value(doc, "EditRebuild3"))
    except Exception:  # noqa: BLE001
        return None


def part_summary(max_features: int = 60) -> dict[str, Any]:
    try:
        sw = connect()
        doc = active_doc(sw)
    except SwError as exc:
        return {"ok": False, "error": str(exc)}

    try:
        doc_type = int(_value(doc, "GetType"))
    except Exception:  # noqa: BLE001
        doc_type = 0
    summary: dict[str, Any] = {
        "ok": True,
        "title": str(_value(doc, "GetTitle")),
        "path": str(_value(doc, "GetPathName")),
        "type": DOC_TYPE_NAMES.get(doc_type, f"未知({doc_type})"),
        "configuration": doc_config(doc),
    }
    try:
        summary["featureCount"] = int(_value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        summary["featureCount"] = None
    try:
        features = list_features(doc)
        summary["featureCountFromTree"] = len(features)
        # 2026-12-21：`features` 是**顶层链**，里面有文件夹（FtrFolder）、Origin、
        # 实体/曲面实体文件夹这些非建模节点，拿 len() 当"特征数"会对不上账
        # （前端盖 v1 的 68 = 66 节点含文件夹）。这里把口径拆开，别让人误读。
        summary["treeNodeCount"] = len(features)
        summary["sketchCount"] = sum(1 for f in features if f.get("type") == "ProfileFeature")
        summary["folderCount"] = sum(1 for f in features if f.get("type") == "FtrFolder")
        summary["modelingFeatureCount"] = len(features) - summary["sketchCount"] - summary["folderCount"]
        summary["features"] = features[:max_features]
        summary["featuresTruncated"] = len(features) > max_features
    except Exception as exc:  # noqa: BLE001
        summary["featureError"] = f"{type(exc).__name__}: {exc}"
    try:
        summary["material"] = read_material(doc)
    except Exception as exc:  # noqa: BLE001
        summary["materialError"] = str(exc)
    return summary


def to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


# ====================================================================== #
# 建模：新建零件 / 草图 / 拉伸 / 切除 / 自校验
#
# 工具契约的形状参考 dshworks/dsh-solidworks（MIT）的 protocol/tools.json，
# 代码是按本机 SW2024 SP0.1 的实测重写的。**下面每一条都是真跑出来的，不是推断**：
#
# 1. `IModelDocExtension.SelectByID2` 在这台机器上必然失败：
#    9 参（Callout 传 None 或 pythoncom.Empty）报 DISP_E_TYPEMISMATCH，
#    7/8 参报「非选择性的参数」。
#    → 选基准面一律用 `IFeature.Select2(False, 0)`；选面用 `Extension.SelectByRay`。
# 2. 切除必须 `Sd=False` 且 T1/T2 都给端条件。`Sd=True` 的 `FeatureCut4`
#    返回 None、一个特征都不生成（盲切、贯穿都如此）。加材料则相反，`Sd=True` 正常。
# 3. `CreateMassProperty` / `CreateMassProperty2` 在晚期绑定下报「找不到成员」，
#    体积要从 `IModelDoc2.GetMassProperties2(status)` 取：12 个 double，SI 单位
#    （0-2 重心 m，3 体积 m3，4 表面积 m2，5 质量 kg）。
# 4. `IPartDoc.GetPartBox(False)` 返回**文档单位**（本机是 mm）、顺序
#    (minX, minY, minZ, maxX, maxY, maxZ)；`True` 才是米。
# 5. 草图坐标与拉伸深度走 COM 时是**米**，所以对外一律收 mm、进来乘 1e-3。
# 6. 中文模板下基准面叫「前视/上视/右视基准面」，树里它们的前三个 `RefPlane`
#    就是这个顺序；草图叫「草图1」，拉伸叫「凸台-拉伸1」，切除叫「切除-拉伸2」
#    （序号共用一条计数）。
# 7. `FeatureExtrusion3` 的方向由 **`Dir`（第 3 参）** 控制，`Flip`（第 2 参）**无效**。
#    2026-12-08 单变量消融（菱形截面 d=35，blind 35）：Flip=T 与 Flip=F 体积和 z 范围
#    完全相同（85750 / [0,35]），把 Flip 换 True 才让 z 变成 [-35,0]。原先 reverse
#    接在 Flip 上，所以 `reverse` 一直是空操作。
# 8. `Dang1`（拔模角）要的是**弧度**，不是度。直接把度数塞进去，拔模角就永远不是你
#    要的那个值。同一消融里 45° 传裸数得到的是"收成尖顶"的错锥。
# 9. `Dchk1`（第 8 参）为 True 才应用拔模——这条 0.3.0 已修，本次复验仍然成立。
# 10. `ModelDocExtension.SaveAs` 的 ExportData 必须给 `VARIANT(VT_DISPATCH, None)`
#    这个"空 DISPATCH"；直接传 `None` 报「类型不匹配」(-2147352571, subcode 4)。
#     Errors/Warnings 同理必须 byref I4。`OpenDoc6` 漏掉 Configuration 报
#     「非选择性的参数」，Errors/Warnings 也得 byref。
# 11. **不要用 `IModelDoc2.Close()`**：本机 SW2024 会把整个进程打死（RPC 失败），
#     只能用 `ISldWorks.CloseDoc(title)`。2026-12-08 受控消融证伪了早前"CloseDoc 会
#     连坐同进程其它文档"的猜测：关一个空件后其它真件仍 same_document=True、文档数
#     仅 4→3 只少目标空件。历史"关空件后真件消失"实为下一条的连错 pid。
# 12. **同一个 COM 客户端进程里的 `GetActiveObject('SldWorks.Application')` 永远绑到
#     同一个实例**（本机实测：新起一个 SldWorks 进程后，同进程 connect() 仍返回旧实例的
#     文档集）；桌面同时开着两个 SldWorks 进程时，想连另一个必须走 bridge 的 pid 切换。
#     拿到"文档数为 0"的实例不一定是"文档丢了"，更可能是连错了 pid —— 脚本开头务必
#     打印 pid 与 ROT 里全部 `SolidWorks_PID_*` 再判断。
# ====================================================================== #

MM = 0.001

# swEndConditions_e
END_BLIND = 0
END_THROUGH_ALL = 1
END_MID_PLANE = 6
END_THROUGH_ALL_BOTH = 9

END_CONDITIONS = {
    "blind": END_BLIND,
    "through_all": END_THROUGH_ALL,
    "through_all_both": END_THROUGH_ALL_BOTH,
    "mid_plane": END_MID_PLANE,
}

# swUserPreferenceStringValue_e
PREF_DEFAULT_TEMPLATE = {"part": 8, "assembly": 9, "drawing": 10}
TEMPLATE_NAMES = {
    "part": ("gb_part.prtdot", "part.prtdot"),
    "assembly": ("gb_assembly.asmdot", "assembly.asmdot"),
    "drawing": ("gb.drwdot", "drawing.drwdot"),
}

# 树里不属于建模的节点（文件夹、传感器、注释…），统计特征时跳过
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


def open_documents(sw) -> list:
    """当前打开的所有文档（本机 GetDocuments 是属性，空时返回 None）。

    **2026-12-13 修正（B4）**：集合里会混进坏 dispatch —— 遍历时对某一项取
    `GetBodies2` 会抛 `AttributeError: GetDocuments.GetBodies2`（那项根本不是
    文档对象）。现在用"读得到标题"当健康判据：一旦发现坏项，整份列表换成
    `FirstDocument`/`GetNext` 链的结果（链上没有这种混合）。`focus_doc` 也
    吃这个函数，所以它顺带变稳。
    """
    try:
        raw = _value(sw, "GetDocuments")
    except Exception:  # noqa: BLE001
        return _open_documents_via_chain(sw)
    if raw is None:
        return []
    docs = [d for d in raw if d is not None] if isinstance(raw, (list, tuple)) else [raw]
    good = [d for d in docs if doc_title(d)]
    if len(good) == len(docs):
        return good
    chained = _open_documents_via_chain(sw)
    return chained or good


def _open_documents_via_chain(sw) -> list:
    """`FirstDocument` → `GetNext` 链式遍历（GetDocuments 不可靠时的兜底）。"""
    out: list = []
    try:
        doc = _value(sw, "GetFirstDocument")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while doc is not None and guard < 500:
        guard += 1
        out.append(doc)
        try:
            doc = _value(doc, "GetNext")
        except Exception:  # noqa: BLE001
            break
    return out



def same_document(a, b) -> bool:
    """两个 COM 文档引用是否指向同一文档。

    wrapper 身份不可靠：OpenDoc6 对已打开的文件可能返回新 wrapper 包同一个
    IUnknown，`a is b` 会误判成两个文档。标题 + 路径比对最稳——open 只开
    磁盘文件，路径必非空，重复路径即同一文档。
    """
    try:
        return doc_title(a) == doc_title(b) and doc_path(a) == doc_path(b)
    except Exception:  # noqa: BLE001
        return a == b


def doc_title(doc) -> str:
    try:
        return str(_value(doc, "GetTitle"))
    except Exception:  # noqa: BLE001
        return ""


def doc_path(doc) -> str:
    try:
        return str(_value(doc, "GetPathName"))
    except Exception:  # noqa: BLE001
        return ""


def _activate_doc_by_name(sw, name: str) -> bool:
    """把指定文档切到活动位，两种 COM 绑定都兜。

    2026-12-13 实测（G24 卡点）：本机 gen_py 早期绑定下 ActivateDoc3/2 的 Errors 参数
    必须是普通 int，传 VARIANT 直接 TypeError；动态绑定那边反过来只认 VARIANT byref。
    旧实现只试 VARIANT，TypeError 又被裸 except 吞掉 —— 于是"需要真的切换时必然失败"，
    只有目标本来就在活动位时才看起来正常。这里 plain 先试、VARIANT 兜底。

    **2026-12-13 修正（B3）**：光"不抛异常"不等于切过去了。本机实测
    `ActivateDoc3("紧箍咒-整体.SLDPRT", False, 0, 0)` 返回 `(<COMObject>, 0)`
    看起来成功，`ActiveDoc` 却仍是空壳「零件78」——只给标题不生效，**传全路径
    才真的切**。现在每次调用后都回读活动文档比对，对不上继续换候选/换调用形式，
    全都不成才返回 False。调用方拿到 False 就应该停，别继续读 ActiveDoc。
    """
    target = str(name or "").strip()
    if not target:
        return False

    # 候选：原样、绝对路径、剥掉工程图「 - 图纸N」后缀的裸名
    cands: list[str] = []

    def _add(value: str) -> None:
        value = str(value or "").strip()
        if value and value not in cands:
            cands.append(value)

    _add(target)
    _add(target.split(" - 图纸")[0])
    try:
        _add(os.path.abspath(os.path.expanduser(target)))
    except Exception:  # noqa: BLE001
        pass

    # 只给标题时自己反查全路径：本机"传标题"切不过去，"传路径"才行。
    try:
        wanted = {os.path.basename(os.path.normcase(c.split(" - 图纸")[0])) for c in cands}
        doc = _value(sw, "GetFirstDocument")
        guard = 0
        while doc is not None and guard < 200:
            guard += 1
            title = os.path.normcase(doc_title(doc).split(" - 图纸")[0].strip())
            if title and os.path.basename(title) in wanted:
                _add(doc_path(doc))
            doc = _value(doc, "GetNext")
    except Exception:  # noqa: BLE001
        pass

    for cand in cands:
        if _active_matches(sw, cand):  # 本来就在活动位，省一次切换
            return True
        for call in (
            lambda c=cand: sw.ActivateDoc3(c, False, 0, 0),
            lambda c=cand: sw.ActivateDoc2(c, False, 0),
            lambda c=cand: sw.ActivateDoc3(c, False, 0, _byref_int(0)),
            lambda c=cand: sw.ActivateDoc2(c, False, _byref_int(0)),
        ):
            try:
                call()
            except Exception:  # noqa: BLE001
                continue
            if _active_matches(sw, cand):
                return True
    return False


def _active_matches(sw, wanted: str) -> bool:
    """活动文档是不是 `wanted`（标题 / 全路径 / 文件名尾，均剥「 - 图纸N」）。"""
    try:
        doc = sw.ActiveDoc
    except Exception:  # noqa: BLE001
        return False
    if doc is None:
        return False
    want = os.path.normcase(str(wanted or "").strip().split(" - 图纸")[0])
    if not want:
        return False
    want_base = os.path.basename(want)
    try:
        title = os.path.normcase(doc_title(doc).split(" - 图纸")[0].strip())
        path = os.path.normcase(doc_path(doc))
    except Exception:  # noqa: BLE001
        return False
    if not title:
        return False
    if want in (title, path):
        return True
    return want_base in (os.path.basename(title), os.path.basename(path)) and bool(want_base)



def open_document_by_path(sw, path: str, doc_type: int, options: int = 1):
    """按路径打开文档，两种 COM 绑定都兜。返回 (doc, errs, warns)。

    2026-12-13 实测（BOM 探针逼出来的，与 focus_doc 同根因）：本机 gen_py 早期绑定下
    `OpenDoc6` 的 Errors/Warnings 必须是普通 int，传 `_byref_int()` 的 VARIANT 直接
    `TypeError: int() argument ... not 'VARIANT'`，旧实现把整个 open op 打死。
    这里 plain (..., 0, 0) 先试、VARIANT byref 兜底。
    """
    attempts = (
        lambda: sw.OpenDoc6(path, doc_type, options, "", 0, 0),
        lambda: sw.OpenDoc6(path, doc_type, options, "",
                            _byref_int(0), _byref_int(0)),
    )
    last_error = None
    for call in attempts:
        try:
            got = call()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            continue
        if isinstance(got, tuple):
            doc, errs, warns = (list(got) + [0, 0])[:3]
            return doc, getattr(errs, "value", errs), getattr(warns, "value", warns)
        return got, 0, 0
    if last_error is not None:
        raise SwError("COM_ERROR：OpenDoc6 调用失败（%s: %s）"
                      % (type(last_error).__name__, str(last_error)[:160]))
    return None, 0, 0


def import_foreign_document(sw, path: str):
    """导入外来 CAD 文件（STEP/IGES 等）为临时 SolidWorks 文档。

    OpenDoc6 对 STEP/STP/IGS/IGES 返回 2097152；实测走
    `GetImportFileData(path)` 取默认导入选项，再 `LoadFile4(path, "r", importData, errors)`，
    errors 用 byref I4，返回 ``(doc, errors_value)``。载入后文档是无路径临时零件
    （标题 model.SLDPRT），调用方负责导出/关闭。
    """
    if VARIANT is None:
        _require_win32com()
    try:
        import_data = _value(sw, "GetImportFileData", path)
    except Exception as exc:  # noqa: BLE001
        raise SwError("CAD_IMPORT_FAILED：GetImportFileData 失败（%s: %s）"
                      % (type(exc).__name__, str(exc)[:160])) from exc
    if import_data is None:
        raise SwError("CAD_IMPORT_FAILED：SolidWorks 未返回导入选项（GetImportFileData=None）：%s" % path)
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

    def _call(target):
        got = _value(target, "LoadFile4", path, "r", import_data, errors)
        return got

    last_error = None
    doc = None
    for attempt in ("bound", "dynamic"):
        try:
            if attempt == "bound":
                doc = _call(sw)
            else:
                ole = getattr(sw, "_oleobj_", None)
                if ole is None:
                    raise SwError("CAD_IMPORT_FAILED：无法取得 SolidWorks 的 _oleobj_ 以重试 LoadFile4")
                from win32com.client import dynamic as _win32_dynamic
                dyn = _win32_dynamic.DumbDispatch(ole, PROGID)
                doc = _call(dyn)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt == "bound":
                continue
            raise SwError("CAD_IMPORT_FAILED：LoadFile4 失败（%s: %s）"
                          % (type(exc).__name__, str(exc)[:200])) from exc
    if isinstance(doc, (tuple, list)):
        vals = list(doc)
        doc = vals[0] if vals else None
    err_val = getattr(errors, "value", 0)
    if doc is None:
        raise SwError("CAD_IMPORT_FAILED：LoadFile4 未返回文档（errors=%s）：%s" % (err_val, path))
    return doc, err_val


def focus_doc(sw, name: str = ""):
    """按标题 / 全路径 / 文件名尾匹配定位文档，并把它激活（草图必须活动文档）。

    激活后必须回读 `sw.ActiveDoc` 校验：SW 在弹窗、模态保存或状态锁定时
    `ActivateDoc3` 会"调用成功但不真的切过去"，此时直接返回 ActiveDoc 等于
    把别的文档（常见是抢了活动位的空壳「零件1」）当成目标件读，读出来的数
    据全是错的还看不出来。校验不过就抛 ACTIVATE_FAILED，让调用方立刻停。
    """
    if not name:
        return active_doc(sw)
    target = name.strip()
    # 工程图的标题是「文件名 - 图纸N」，切过图纸就变。调用方常拿上一轮拿到的
    # 标题来调（尤其多图纸流程），所以第一轮没命中时，把" - 图纸N"剥掉再比一轮。
    # 注意必须两轮分开：图纸与同名装配体（xxx.SLDASM ↔ xxx - 图纸1）的裸名相同，
    # 混在一轮里会先撞上装配体（G26 踩过，焦点被拉回 asm）。
    bare = target.split(" - 图纸")[0].strip() if " - 图纸" in target else target
    lowered = target.lower()
    bare_lowered = bare.lower()
    bare_stem = os.path.splitext(bare)[0].lower()

    def _path_key(value):
        text = str(value or "").strip().strip('"')
        if not text:
            return ""
        # 多次转义/拼接可能留下重复分隔符（如 out\\文件 或正反斜杠混用），
        # 归一后再比路径，否则明明开着该文档也会误报 DOC_NOT_OPEN。
        text = re.sub(r"[\\/]+", lambda _m: os.sep, text)
        try:
            text = os.path.normpath(text)
        except Exception:  # noqa: BLE001
            pass
        return text.lower()

    target_key = _path_key(bare)

    def _match(doc, allow_bare):
        title = doc_title(doc)
        path = doc_path(doc)
        path_key = _path_key(path)
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        if (
            lowered in (title.lower(), path.lower())
            or (target_key and path_key == target_key)
            or (target_key and path_key.endswith(os.sep + target_key))
            or os.path.basename(path_key) == os.path.basename(target_key)
            or stem == lowered
        ):
            return True
        if not allow_bare:
            return False
        title_bare = title.split(" - 图纸")[0].strip().lower()
        # 裸名兜底只认工程图（标题带「 - 图纸N」）或裸名本身完全等于目标，
        # 避免把同名的 .SLDASM/.SLDPRT 当成工程图。
        return (bare_lowered == title.lower()
                or (bare_lowered in (title_bare, path.lower()) and " - 图纸" in title)
                or (bare_stem and bare_stem == stem and " - 图纸" in title))

    for allow_bare in (False, True):
        for doc in open_documents(sw):
            if not _match(doc, allow_bare):
                continue
            title = doc_title(doc)
            path = doc_path(doc)
            cur = active_doc_or_none(sw)
            if cur is not None and same_document(cur, doc):
                return cur
            # 刚保存/刚建完的文档偶尔"当场切不过去"，隔一拍就正常，所以给三次
            # 机会（标题 → 全路径 → 文件名），每次回读 ActiveDoc；三次都不成
            # 才认定是真锁住。只认回读结果，不看 ActivateDoc3 的返回值——
            # 本机它返回的是 COMObject，不是错误码。
            candidates = []
            for cand in (title, title.split(" - 图纸")[0].strip(), path,
                         os.path.basename(path)):
                if cand and cand not in candidates:
                    candidates.append(cand)
            got = title
            for attempt in range(3):
                for cand in candidates:
                    _activate_doc_by_name(sw, cand)
                    cur = active_doc_or_none(sw)
                    if cur is not None and same_document(cur, doc):
                        return cur
                    got = doc_title(cur) if cur is not None else "None"
                if attempt < 2:
                    time.sleep(0.2)
            raise SwError(
                f"ACTIVATE_FAILED：未能将活动文档切换到 {title!r}"
                f"（当前活动文档是 {got!r}，可能有模态弹窗或文档被锁定）"
            )
    # R6：只说"没有打开名为 X 的文档"，调用方只能靠猜下一个 doc 该传什么。
    # 把当前打开的都列出来（最多 6 个），一次就能改对。
    titles = []
    try:
        for doc in open_documents(sw):
            t = doc_title(doc) or "（未命名）"
            if t not in titles:
                titles.append(t)
    except Exception:  # noqa: BLE001
        pass
    if titles:
        extra = "；当前打开 %d 个：%s" % (len(titles), "、".join(titles[:6]))
        if len(titles) > 6:
            extra += " …"
    else:
        extra = "；当前没有打开任何文档"
    raise SwError(f"DOC_NOT_OPEN：没有打开名为 {name!r} 的文档{extra}")


def is_read_only(doc) -> bool:
    """文档是不是只读打开的（`IModelDoc2.IsOpenedReadOnly`，它是属性不是方法）。"""
    try:
        return bool(_value(doc, "IsOpenedReadOnly"))
    except Exception:  # noqa: BLE001
        return False


def is_dirty(doc) -> bool:
    """文档有没有未保存的改动（`GetSaveFlag`）。

    本机 SW2024 SP0.1 实测的四种状态：
      新建空壳            → False
      有实体、从未保存    → True
      已保存、未再改      → False
      已保存之后又改过    → True
    所以它能当"有改动"的判据，但不能当"是空壳"的判据（空壳也是 False）。
    """
    try:
        return bool(_value(doc, "GetSaveFlag"))
    except Exception:  # noqa: BLE001
        return False


def _ensure_rebuilt_before_save(doc) -> str:
    """保存前无条件重建，返回错误文案（空串=可保存）。

    SW 在文档仍处于待重建状态时调用 Save2/SaveAs 会弹
    「您想在保存前重建文档吗？」模态框，把 COM 调用方挂死。
    **不能只看 NeedsRebuild2**：2026-12-22 实机复现失败薄壁切除后
    `NeedsRebuild2=False`、`GetSaveFlag=True`，但直接 Save2 仍弹该框挂住；
    同文档先调 `EditRebuild3` 再 Save2 即 281 ms 正常落盘。
    因此这里每次都先 EditRebuild3，重建后再查仍待重建才中止保存。
    """
    try:
        ok = bool(_value(doc, "EditRebuild3"))
    except Exception as exc:  # noqa: BLE001
        return f"REBUILD_FAILED：保存前重建失败（{type(exc).__name__}: {exc}）"
    if not ok:
        return "REBUILD_FAILED：EditRebuild3 返回 False，已中止保存"
    still = needs_rebuild(doc)
    if still is True:
        return ("NEEDS_REBUILD：保存前重建后文档仍处于待重建状态（请先修正特征错误）；"
                "已中止保存，避免弹「保存前重建文档」模态框卡死")
    return ""


def save_in_place(doc) -> dict[str, Any]:
    """静默原地保存（已命名的文档）。返回 {ok, dirty, error}。

    `IModelDoc2.Save2(Silent)` 的返回值是**错误码不是布尔**：0 = 成功。
    0.3.0 之前本仓用 `bool(Save2(...))` 判断，成功时 rc=0 被当成 False，
    于是每次原地保存都误报 SAVE_FAILED —— 这个 bug 在这里一并绕开：
    先看 rc，再用 `GetSaveFlag` 回读确认脏标记真的落了，两道都过才算成功。

    保存前先处理待重建状态（`EditRebuild3`），避免 SW 弹
    「您想在保存前重建文档吗？」模态框卡住调用方。

    实测（SW2024 SP0.1，90366 字节的件、有未保存改动）：
      Save2(0) → rc=0，耗时 297 ms，GetSaveFlag True→False，文件 mtime 变。
    不弹任何框。
    """
    out = {"ok": False, "dirty": True, "error": ""}
    # 只读文档上 Save2 会弹"另存为"模态框，把 SW 主线程和整条桥一起卡死
    # （2026-12-09 实测：120 s 超时，后续 status/census 全部 30 s 超时）。
    # 这里必须先挡，不能用超时去兜。
    if is_read_only(doc):
        out["error"] = "READ_ONLY_DOC：文档是只读打开的，存不回去；要落盘请先 close 再用 open(readOnly=false) 重开（或另存）"
        return out
    # 未命名文档同理，而且更常见：新建零件从未保存时 Save2 找不到路径，
    # SW 直接弹同一个「另存为」模态框（2026-12-13 实测：脚本挂在 Save2 上
    # 20+ 分钟，那个 #32770 窗口事后仍在；PostMessage WM_CLOSE / IDCANCEL
    # 都返回 True 但窗口不消失、EnumChildWindows 枚举到 0 个子控件）。
    # 必须前置挡：新建件一律走 save_as(doc, path)。
    if not doc_path(doc):
        out["error"] = ("SAVE_AS_REQUIRED：文档还没有文件名（从未保存），Save2 会弹「另存为」"
                        "模态框并卡死调用方；请改用 sw_com.save_as(doc, path)")
        return out
    try:
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        pass
    rebuild_error = _ensure_rebuilt_before_save(doc)
    if rebuild_error:
        out["error"] = rebuild_error
        return out
    try:
        import time as _time
        _t0 = _time.perf_counter()
        rc = _value(doc, "Save2", 0)
        out["ms"] = int((_time.perf_counter() - _t0) * 1000)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        rc_int = int(rc)
    except Exception:  # noqa: BLE001
        rc_int = -1
    if rc_int != 0:
        out["error"] = f"Save2 返回错误码 {rc_int}"
        return out
    # 回读：rc=0 也可能什么都没写（只读件等情况），脏标记要真的清掉。
    try:
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        out["dirty"] = False
    if out["dirty"]:
        out["error"] = "Save2 报成功但文档仍有未保存改动"
        return out
    out["ok"] = True
    # 慢存盘提示：工程图首次存盘要整图重建（#4 手轮实测 212 706 ms，SW 界面
    # 全程无响应），调用方 120 s 前台超时后容易误判"还在跑"。把耗时说清楚，
    # 别让人以为是桥卡死。
    if int(out.get("ms") or 0) > 40000:
        out["slow"] = True
        out["hint"] = ("很慢但正常：工程图/大件首次存盘要整图重建，SW 主线程"
                       "在此期间不响应任何 op；已落盘并清掉脏标记。")
    return out


def save_as(doc, path: str, backup: bool = True) -> dict[str, Any]:
    """另存到指定路径：`ModelDocExtension.SaveAs` + `Options=1`(Silent)。

    为什么必须有它（2026-12-13 实测定论）：
      · `doc.SaveAs3(path, 0, 2)` 在本机 SW2024 SP0.1 上**恒返回 0 且不写盘**
        —— 静默失败，最容易让人以为"存上了"；
      · `save_in_place` 在未命名文档上会弹「另存为」模态框，把调用方挂死
        （save_in_place 现在已前置拦掉，见那里的 SAVE_AS_REQUIRED）；
      · 唯一稳定的是 `Extension.SaveAs(Name, Version=0, Options=1,
        ExportData=空 DISPATCH, Errors, Warnings)`。Errors/Warnings 必须是
        **byref I4 的 VARIANT**，传普通 int 直接 DISP_E_TYPEMISMATCH。

    覆盖保护（沿用 0.3.1 口径）：目标已存在且不是本文档当前文件时，先在同
    目录做原子重命名备份再写；成功删备份，失败回滚。绝不先 os.remove ——
    删成功但 SaveAs 失败会永久丢件。

    返回 `{ok, path, bytes, errors, warnings, backup, error}`；失败不抛。
    """
    out: dict[str, Any] = {"ok": False, "path": "", "bytes": 0, "errors": None,
                           "warnings": None, "backup": "", "error": ""}
    raw = str(path or "").strip()
    if not raw:
        out["error"] = "BAD_REQUEST：save_as 要给目标路径"
        return out
    target = os.path.abspath(os.path.expanduser(raw))
    out["path"] = target
    parent = os.path.dirname(target)
    if parent and not os.path.isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            out["error"] = f"PATH_ERROR：目标目录建不出来（{exc}）"
            return out

    rebuild_error = _ensure_rebuilt_before_save(doc)
    if rebuild_error:
        out["error"] = rebuild_error
        return out

    try:
        current = doc_path(doc)
    except Exception:  # noqa: BLE001
        current = ""
    same_file = bool(current) and os.path.normcase(os.path.abspath(current)) == os.path.normcase(target)

    bak = ""
    if backup and os.path.exists(target) and not same_file:
        bak = target + ".saveas-backup-" + uuid.uuid4().hex[:12]
        try:
            os.rename(target, bak)
        except OSError as exc:
            out["error"] = f"FILE_LOCKED：目标文件不可替换 {target}（{exc}）"
            return out
        out["backup"] = bak

    def rollback() -> None:
        if bak and os.path.exists(bak):
            try:
                if os.path.exists(target):
                    os.remove(target)
                os.rename(bak, target)
            except OSError:
                pass  # 回滚失败就留着 .saveas-backup-* 供人工恢复，不静默删

    try:
        if pythoncom is None or VARIANT is None:
            _require_win32com()
    except Exception as exc:  # noqa: BLE001
        rollback()
        out["error"] = f"COM_ERROR：{exc}"
        return out

    errs = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)  # type: ignore[union-attr]
    warns = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)  # type: ignore[union-attr]
    null = VARIANT(pythoncom.VT_DISPATCH, None)  # type: ignore[union-attr]
    try:
        rc = doc.Extension.SaveAs(target, 0, 1, null, errs, warns)
        out["errors"] = getattr(errs, "value", None)
        out["warnings"] = getattr(warns, "value", None)
    except Exception as exc:  # noqa: BLE001
        rollback()
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    out["ok"] = bool(rc) and os.path.exists(target)
    if out["ok"]:
        out["bytes"] = os.path.getsize(target)
        if bak and os.path.exists(bak):
            try:
                os.remove(bak)
            except OSError:
                pass
    else:
        rollback()
        if not out["error"]:
            out["error"] = f"SaveAs 返回 {rc!r} 且目标不存在（errors={out['errors']}, warnings={out['warnings']}）"
    return out


def close_document(sw, doc, discard: bool = True) -> dict[str, Any]:
    """安静地关掉一个文档：`ISldWorks.CloseDoc(title)`。

    `discard=True`（默认）先 `SetSaveFlag()` 清脏标记再关——**等于放弃改动**。
    0.3.1 起这个默认值只给"守卫回收"这类明确不需要内容的场景用；
    正常调用方应该先存盘（`save_in_place` / Extension.SaveAs）再关，
    见 ops_document.close 的 `save` 参数。传 `discard=False` 时不清脏标记。

    **只能用 CloseDoc。** `IModelDoc2.Close()` 在本机 SW2024 上会把整个
    SLDWORKS 打死：实测 `(-2147023170, '远程过程调用失败。')`，紧接着
    `NewDocument` 报 `(-2147023174, 'RPC 服务器不可用。')`，进程消失。
    一次都不要试。

    `SetSaveFlag()` 只改内存里的脏标记，不写盘——它换来的是 CloseDoc 不弹
    保存确认框。四种状态实测都不弹、不挂：空壳 338ms、有实体未保存 292ms、
    已保存后又改 295ms、已保存未改 356ms。

    标题**必须在关闭那一刻现读**：SaveAs 之后标题会从「零件2」变成文件名，
    拿旧标题调 CloseDoc 是静默空操作（不报错、也不关）。
    """
    out = {"title": "", "path": "", "dirty": False, "closed": False, "error": ""}
    try:
        out["title"] = doc_title(doc)
        out["path"] = doc_path(doc)
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        return out
    if not out["title"]:
        out["error"] = "拿不到标题"
        return out

    # 未显式 discard 时，脏文档不能直接 CloseDoc：SW 可能弹保存/重建确认框
    # 把自动化调用挂死。必须先 save_in_place/save_as 把脏标记清掉。
    if not discard and out["dirty"]:
        out["error"] = ("SAVE_BEFORE_CLOSE_REQUIRED：文档仍有未保存改动；请先调 "
                        "save_in_place/save_as 保存，或显式 discard=True 丢弃改动")
        return out

    if discard:
        try:
            _value(doc, "SetSaveFlag")
        except Exception:  # noqa: BLE001
            pass  # 标记失败也照关：CloseDoc 依旧不弹框（实测），顶多丢内存副本

    try:
        sw.CloseDoc(out["title"])
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    out["closed"] = True
    return out


def open_titles(sw) -> list[str]:
    """当前打开的文档标题。判定"关掉了没有"必须回读这个，不能只看没抛异常。"""
    return [doc_title(d) for d in open_documents(sw)]


# ---------------------------------------------------------------- 草稿文档守卫（2026-12-16）
# 背景：写探针/调试脚本时反复 NewDocument 出「零件N」测试板，跑完不关，
# SW 里堆了 16 个还只留一句"忘了关"。用户要求用机制堵死，不再靠记性。
#
# 约定：
#   1. 探针/调试要建临时零件，一律
#          with sw_com.scratch_part(sw) as doc: ...
#      退出（正常/异常都算）自动 close_document(discard=True)，改动直接丢弃。
#   2. 同时在开的草稿有上限（默认 2，SW_FORGE_SCRATCH_LIMIT 可改）：
#      超了先把最老的关掉再建——就算忘了 with，最多也堆 2 个。
#      注意只计入通过本入口建的草稿，不碰用户/桥建的其他文档。
#   3. 每次新建/关闭都记到 %TEMP%\sw-forge-scratch\open.json。
#   4. atexit 兜底：进程退出（含未捕获异常）时把仍登记在册且还开着的草稿关掉。
#   5. 进程被硬杀（atexit 没跑到）也没事：下一次跑 scratch_part / sweep 时
#      会读这份账，把还在的旧草稿先收掉。

SCRATCH_LIMIT_DEFAULT = 2


def _scratch_registry_path() -> str:
    return os.path.join(tempfile.gettempdir(), "sw-forge-scratch", "open.json")


def _scratch_load() -> list:
    try:
        with open(_scratch_registry_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _scratch_save(items: list) -> None:
    p = _scratch_registry_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
    except Exception:  # noqa: BLE001
        pass


def _scratch_limit() -> int:
    raw = os.environ.get("SW_FORGE_SCRATCH_LIMIT", "")
    try:
        v = int(str(raw).strip())
        return v if v > 0 else SCRATCH_LIMIT_DEFAULT
    except Exception:  # noqa: BLE001
        return SCRATCH_LIMIT_DEFAULT


def _scratch_live(sw) -> dict:
    """还开着且尚未落盘的文档：title -> doc。已 SaveAs 的不算草稿。"""
    out = {}
    for d in open_documents(sw):
        t = doc_title(d)
        if t and not doc_path(d):
            out[t] = d
    return out


def _scratch_reconcile(sw) -> list:
    """拿现场校正账本：不在现场的/已落盘的条目划掉。返回校正后的条目。"""
    live = _scratch_live(sw)
    items = [it for it in _scratch_load() if it.get("title") in live]
    _scratch_save(items)
    return items


def sweep_scratch_docs(sw, pid=None) -> dict:
    """把账本里还挂着的草稿全关掉（丢改动）。硬杀后/收尾时用。

    pid 给定就只收该进程登记的（atexit 兜底只清自己的，别误关别的活进程的草稿）。
    """
    items = _scratch_reconcile(sw)
    if pid is not None:
        items = [it for it in items if it.get("pid") == pid]
    live = _scratch_live(sw)
    closed, failed = [], []
    for it in items:
        title = it.get("title", "")
        doc = live.get(title)
        if doc is None:
            continue
        try:
            res = close_document(sw, doc, discard=True)
        except Exception as exc:  # noqa: BLE001
            failed.append({"title": title, "error": str(exc)[:120]})
            continue
        if res.get("closed"):
            closed.append(title)
        else:
            failed.append({"title": title, "error": res.get("error") or "未关闭"})
    _scratch_save([it for it in _scratch_load() if it.get("title") not in closed])
    return {"closed": closed, "failed": failed}


def new_scratch_part(sw, kind: str = "part", template: str = ""):
    """新建一个**草稿**零件并纳入守卫（登记 + 超限自动关最老的）。返回文档对象。

    只用于探针/调试的临时测试件。写完一定要用 scratch_part() 的 with，
    或手动 close_scratch_part(sw, doc)。

    上限按**本进程**的草稿数计（桥的常驻进程和探针进程互不影响账）。
    """
    items = _scratch_reconcile(sw)
    live = _scratch_live(sw)
    mine_pid = os.getpid()
    mine = [it for it in items if it.get("pid") == mine_pid]
    limit = _scratch_limit()
    # 超限：先把本进程最老的关掉（丢改动），保证同时最多 limit 个草稿
    while len(mine) >= limit:
        old = mine.pop(0)
        items = [it for it in items if it is not old]
        doc = live.get(old.get("title"))
        if doc is not None:
            try:
                close_document(sw, doc, discard=True)
            except Exception:  # noqa: BLE001
                pass
        live.pop(old.get("title"), None)
    new_document(sw, kind=kind, template=template)
    doc = active_doc(sw)
    title = doc_title(doc)
    items.append({"title": title, "pid": mine_pid, "ts": time.time()})
    _scratch_save(items)
    return doc


def close_scratch_part(sw, doc) -> dict:
    """关掉一个草稿（丢改动）并从账本划掉。已在跑 with 的 finally 里调用。"""
    title = doc_title(doc)
    res = close_document(sw, doc, discard=True)
    gone = res.get("title") or title
    items = [it for it in _scratch_load() if it.get("title") not in (title, gone)]
    _scratch_save(items)
    return res


@contextlib.contextmanager
def scratch_part(sw, kind: str = "part", template: str = ""):
    """探针专用：with sw_com.scratch_part(sw) as doc: —— 退出即关，不留垃圾。"""
    doc = new_scratch_part(sw, kind=kind, template=template)
    try:
        yield doc
    finally:
        try:
            close_scratch_part(sw, doc)
        except Exception:  # noqa: BLE001
            pass


def _scratch_atexit() -> None:
    """进程退出兜底：把本进程登记过、还开着的草稿全部关掉。"""
    if not _scratch_load():
        return
    try:
        try:
            pythoncom.CoInitialize()
        except Exception:  # noqa: BLE001
            pass
        sw = connect()
        sweep_scratch_docs(sw, pid=os.getpid())
    except Exception:  # noqa: BLE001
        pass


atexit.register(_scratch_atexit)


# ---------------------------------------------------------------- 进程内存
# 文档只增不减的账要能量化：关一个文档到底回收多少 MB。
# 全部走 ctypes + kernel32/psapi，不引第三方包（本机 pywin32 有，psutil 没有）。

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_VM_READ = 0x0010


def _sldworks_pid() -> int | None:
    """按进程名找到 SLDWORKS.exe 的 pid（Toolhelp 快照，取第一个）。"""
    if pythoncom is None:
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:  # noqa: BLE001
        return None

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_char * 260),
        ]

    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)
        if snap == -1:
            return None
        try:
            entry = PROCESSENTRY32()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
            ok = k32.Process32First(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile.decode("mbcs", "ignore").lower()
                if name == "sldworks.exe":
                    return int(entry.th32ProcessID)
                ok = k32.Process32Next(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:  # noqa: BLE001
        return None
    return None


def sw_memory_mb() -> int | None:
    """SLDWORKS 的私有内存（MB）。读不到返回 None，绝不因为测内存把主流程搞挂。"""
    pid = _sldworks_pid()
    if not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            counters = PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None
            return int(counters.PrivateUsage // (1024 * 1024))
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return None


def _feature_key(feat):
    """特征去重键。优先 GetID，退化到 (名字, 类型)。"""
    try:
        return ("id", int(_value(feat, "GetID")))
    except Exception:  # noqa: BLE001
        try:
            return ("nm", str(_value(feat, "Name")), str(_value(feat, "GetTypeName2")))
        except Exception:  # noqa: BLE001
            return ("obj", id(feat))


def tree_items(doc) -> list[tuple[str, str, Any]]:
    """特征树里（去掉文件夹）的 (名字, 类型, 特征对象)，保持树里的顺序。

    **必须递归子特征**：SolidWorks 把实体/曲面特征挂在「实体」「曲面实体」两个
    文件夹的**子特征链**上，只走顶层 `GetNextFeature` 会完全看不到它们
    （2026-12-10 实测：一个旋转曲面零件的顶层链表只有 19 个节点，里面没有
    「曲面-旋转1」，于是 `find_feature` 返回 None、`_select_bodies` 一个体都选不上）。
    """
    items: list[tuple[str, str, Any]] = []
    seen: set = set()
    budget = [0]

    def walk(first):
        feat = first
        while feat is not None and budget[0] < 4000:
            budget[0] += 1
            key = _feature_key(feat)
            if key in seen:
                # 2026-12-10 实测：SW 的父子链会回指——「凸台-拉伸1」的子链里是
                # 「草图1」，而草图1 的 GetNextFeature 又回到顶层的凸台，递归会
                # 一路套到深 139 层、撞满 4000 节点预算（单次 tree_items 79 s）。
                # 见过就跳过，递归深度因此被特征总数钳住。
                try:
                    feat = _value(feat, "GetNextFeature")
                except Exception:  # noqa: BLE001
                    return
                continue
            seen.add(key)
            try:
                name = str(_value(feat, "Name"))
            except Exception:  # noqa: BLE001
                name = "?"
            try:
                kind = str(_value(feat, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                kind = "?"
            try:
                sub = _value(feat, "GetFirstSubFeature")
            except Exception:  # noqa: BLE001
                sub = None
            if kind not in TREE_SKIP_TYPES:
                items.append((name, kind, feat))
            if sub is not None:
                walk(sub)  # 体特征在文件夹的子链里（顺序：先父后子，尽量贴近树的时序）
            try:
                feat = _value(feat, "GetNextFeature")
            except Exception:  # noqa: BLE001
                break

    try:
        walk(_value(doc, "FirstFeature"))
    except Exception:  # noqa: BLE001
        pass
    return items


def feature_names(doc) -> list[str]:
    return [name for name, _kind, _feat in tree_items(doc)]


def find_feature(doc, name: str):
    lowered = name.strip().lower()
    for item_name, _kind, feat in tree_items(doc):
        if item_name.lower() == lowered:
            return feat
    return None


def mass_properties(doc) -> dict[str, Any]:
    """体积/质量/表面积/重心。单位统一成 mm / kg / mm2。"""
    raw = None
    try:
        raw = _value(doc, "GetMassProperties2", _byref_int(0))
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        try:
            raw = _value(doc, "GetMassProperties")
        except Exception as exc:  # noqa: BLE001
            raise SwError(f"COM_NULL：读不到质量属性（{type(exc).__name__}: {exc}）") from exc
    if raw is None:
        raise SwError("COM_NULL：读不到质量属性")
    vals = [float(v) for v in raw]
    if len(vals) < 6:
        raise SwError(f"COM_ERROR：质量属性返回 {len(vals)} 个数，少于 6 个")
    volume_m3 = vals[3]
    density = (vals[5] / volume_m3) if volume_m3 else 0.0
    return {
        "volume_mm3": volume_m3 * 1e9,
        "surface_area_mm2": vals[4] * 1e6,
        "mass_kg": vals[5],
        "density_kg_m3": density,
        "center_mm": [vals[0] / MM, vals[1] / MM, vals[2] / MM],
    }


def part_box_mm(doc) -> dict[str, Any] | None:
    """包围盒（mm）。GetPartBox(False) 给文档单位，本机是 mm。"""
    try:
        raw = _value(doc, "GetPartBox", False)
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None
    try:
        vals = [float(v) for v in raw]
    except Exception:  # noqa: BLE001
        return None
    if len(vals) < 6:
        return None
    lo = vals[0:3]
    hi = vals[3:6]
    return {
        "min_mm": lo,
        "max_mm": hi,
        "size_mm": [hi[i] - lo[i] for i in range(3)],
    }


def _cyl_face_inventory(doc, face_limit: int = 1200, max_list: int = 10) -> dict[str, Any]:
    """数一下件里有多少圆柱面（孔/轴），供 cut 失败时对账。

    2026-12-21：F3/F5 两次 COM_NULL 根因完全不同（草图整块落在已有孔口里 /
    刀底与 r=22 弧槽壁相切形成零厚度），SW 都只回同一句"草图没封闭"。这里给
    **事实清单**（有几个圆柱面、多大直径），不回根因结论——判根因需要草图世界
    坐标，代价高且容易误判。面数超上限就直接跳过，不拖慢主流程。
    """
    try:
        bodies = []
        for body_type, visible in ((0, False), (1, False)):
            bodies = list(_value(doc, "GetBodies2", body_type, visible) or [])
            if bodies:
                break
    except Exception:  # noqa: BLE001
        return {"skipped": True, "reason": "取不到实体"}
    per_body = []
    total = 0
    for body in bodies:
        try:
            cnt = int(_value(body, "GetFaceCount"))
        except Exception:  # noqa: BLE001
            try:
                cnt = len(list(_value(body, "GetFaces") or []))
            except Exception:  # noqa: BLE001
                continue
        per_body.append((body, cnt))
        total += cnt
    if total > face_limit:
        return {"skipped": True, "faceCount": total,
                "reason": f"面数 {total} 超过 {face_limit}，跳过圆柱面清点"}
    dias: list[float] = []
    for body, _cnt in per_body:
        try:
            faces = list(_value(body, "GetFaces") or [])
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            try:
                surf = _value(face, "GetSurface")
                if surf is None or not bool(_value(surf, "IsCylinder")):
                    continue
                params = list(_value(surf, "CylinderParams") or [])
            except Exception:  # noqa: BLE001
                continue
            if len(params) >= 7:
                dias.append(round(float(params[6]) * 2.0 * 1000.0, 2))
    dias.sort()
    return {"skipped": False, "faceCount": total, "solidCount": len(bodies),
            "cylCount": len(dias), "diametersMm": dias[:max_list]}


def _cut_failure_hint(doc, cut: bool) -> str:
    """cut/extrude 返回空时的可执行提示（只在失败路径上付代价）。"""
    parts: list[str] = []
    box = part_box_mm(doc)
    if box:
        size = box.get("size_mm") or [0, 0, 0]
        parts.append("件包围盒 %.1f×%.1f×%.1f mm" % (size[0], size[1], size[2]))
    inv = _cyl_face_inventory(doc)
    if inv.get("skipped"):
        parts.append("圆柱面清点跳过（%s）" % inv.get("reason"))
    elif inv.get("cylCount"):
        parts.append("%d 个圆柱面，直径(mm) 前几个：%s" % (
            inv["cylCount"], ", ".join(("%g" % d) for d in inv["diametersMm"])))
    else:
        parts.append("件里没有圆柱面")
    parts.append(
        "对照这两条：①轮廓是否整体落在上面某个 Ø 之内（落在已有孔口内，刀没有料可切）；"
        "②刀底是否正好与某个面/圆柱壁相切（深度差 <0.01 mm 即零厚度，切不出来）"
    )
    return "；".join(parts)


def geometry_snapshot(doc) -> dict[str, Any]:
    """自校验用的那一组数：体积、质量、表面积、包围盒。

    键名保持 snake_case 原样（volume_mm3 / surface_area_mm2 / mass_kg /
    center_mm / bbox），shot.py 与 run_golden.py 都按这套读。
    失败不抛：写 massError / bboxError 让上层显式报出来，特征树照旧能看。
    """
    out: dict[str, Any] = {}
    try:
        out.update(mass_properties(doc))
    except SwError as exc:
        out["massError"] = str(exc)
    # GetPartBox 只在 IPartDoc 上有；工程图/装配体调它必然报接口缺失，
    # 那种失败会掩盖真正的几何问题，所以先按文档类型挡一道。
    if _doc_type(doc) == SW_DOC_PART:
        box = part_box_mm(doc)
        if box is not None:
            out["bbox"] = box
        else:
            out["bboxError"] = "GetPartBox 返回空（空壳零件或无实体）"
    return out


# ---------------------------------------------------------------------------
# 拓扑 / 回转体自检（2026-12-12）
#
# 背景：Antigravity 等无视觉通道的 agent 调 view 只能拿到体积/bbox，无法判断
# "J 形弯钩被旋转成了轴对称塞子"。这里纯靠面型、柱锥轴共线、内环/环面计数给
# 出可计算的形状线索，不依赖图像识别。判定刻意保守：只在"柱锥面共轴、回转面积
# 占大头、几乎没有自由曲面"时给 axisymmetric_likely，且措辞是条件式提醒，不替
# agent 下最终结论。
# ---------------------------------------------------------------------------

def _vsub(a, b):
    return [a[i] - b[i] for i in range(3)]


def _vdot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _vcross(a, b):
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _vnorm(a):
    return math.sqrt(_vdot(a, a)) or 1.0


def _vunit(a):
    n = _vnorm(a)
    return [x / n for x in a]


def _point_line_dist(p, o, d):
    """点 p 到过 o、方向 d 的直线的距离（mm，入参已为 mm）。"""
    w = _vsub(p, o)
    c = _vcross(w, d)
    return math.sqrt(_vdot(c, c)) / _vnorm(d)


def _cluster_axes(axes, tol_mm):
    """把柱/锥面的轴按"方向平行 + 轴线共线"聚成组。

    axes: [{"origin":[mm], "dir":[单位向量], "radius_mm":float, "kind":str}]
    返回 [{"direction","origin_mm","count","radii_mm"}]，半径去重升序、最多 12 个。
    """
    groups = []
    for ax in axes:
        d = ax["dir"]
        o = ax["origin"]
        placed = False
        for g in groups:
            gd = g["dir"]
            if abs(_vdot(d, gd)) < 0.995:  # 夹角约 >5.7°，不算平行
                continue
            if _point_line_dist(o, g["origin"], gd) > tol_mm:
                continue  # 平行但不共线（如吊钩环轴与直杆轴），另立一组
            if _vdot(d, gd) < 0:
                d = [-x for x in d]
            g["members"].append(ax)
            g["dir"] = _vunit([gd[i] + d[i] for i in range(3)])
            placed = True
            break
        if not placed:
            groups.append({"dir": list(d), "origin": list(o), "members": [ax]})

    out = []
    for g in groups:
        radii = sorted({
            round(float(m.get("radius_mm") or 0.0), 3)
            for m in g["members"]
            if m.get("radius_mm")
        })
        out.append({
            "direction": [round(x, 4) for x in g["dir"]],
            "origin_mm": [round(x, 3) for x in g["origin"]],
            "count": len(g["members"]),
            "radii_mm": radii[:12],
        })
    return out


# ---- 拓扑自检缓存与面数闸门（2026-12-16，R1）----
# o1-live 生产记录：inspect 56 次占总耗时 3477 s（45%），p90 181.8 s、最大 517.6 s，
# 2 次 CHILD_DEAD（328 s / 517 s）。根因是 geometry_diag 对每个面/环/边/顶点逐次
# 走 COM；而"每建一步就 inspect 一次"是常态，同样的几何反复算了 N 遍。
# 这里按「标题 + 路径 + 落盘 mtime/size + 特征树 + 体积」做签名缓存，模型一变签名
# 就变；面数超过上限的复杂件默认跳过（要诊断时显式 force），不再把调用方拖死。
_DIAG_CACHE: dict = {}
_DIAG_CACHE_MAX = 12
DIAG_AUTO_FACE_LIMIT = 150


def _diag_cache_key(doc, volume_mm3=None, features=None) -> str:
    """拓扑自检的缓存签名。任何一项取不到就留空——宁可少命中也不串结果。"""
    title = doc_title(doc) or ""
    path = doc_path(doc) or ""
    parts = [title, path]
    if path and os.path.isfile(path):
        try:
            st = os.stat(path)
            parts += [str(st.st_mtime_ns), str(st.st_size)]
        except Exception:  # noqa: BLE001
            pass
    if features is None:
        try:
            features = list_features(doc)
        except Exception:  # noqa: BLE001
            features = None
    if isinstance(features, list):
        parts.append(",".join(str(f.get("name") if isinstance(f, dict) else f) for f in features))
    else:
        parts.append("?")
    if volume_mm3 is None:
        try:
            volume_mm3 = mass_properties(doc).get("volume_mm3")
        except Exception:  # noqa: BLE001
            volume_mm3 = None
    parts.append("" if volume_mm3 is None else "%.3f" % float(volume_mm3))
    return "|".join(parts)


def geometry_diag(doc, force: bool = False, cache_key: str = None,
                  volume_mm3=None, features=None,
                  auto_face_limit: int = DIAG_AUTO_FACE_LIMIT) -> dict[str, Any]:
    """零件拓扑与回转体倾向诊断。

    只做只读遍历，任何单项失败都跳过/降级，整体不抛（调用方也包了 try）。
    非零件文档返回 skipped。单位统一 mm / mm²。

    force=False 且面数 > auto_face_limit 时直接返回 skipped（带 hint），
    不进去逐面走 COM；force=True 强制跑并写缓存。
    """
    if _doc_type(doc) != SW_DOC_PART:
        return {"ok": False, "skipped": True, "reason": "仅零件文档可做拓扑诊断"}

    key = cache_key if cache_key is not None else _diag_cache_key(
        doc, volume_mm3=volume_mm3, features=features)
    cached = _DIAG_CACHE.get(key)
    if cached is not None:
        out = dict(cached)
        out["cached"] = True
        return out

    bodies = []
    for body_type, visible in ((0, False), (1, False)):
        try:
            bodies = list(_value(doc, "GetBodies2", body_type, visible) or [])
            if bodies:
                break
        except Exception:  # noqa: BLE001
            continue

    # 判"要不要跑"只看计数属性，**不取面数组**（2026-12-16 改）。
    # 实测（滚花螺母_v4，1749 面）：GetFaceCount 15.5 ms / GetEdgeCount 2.8 ms /
    # GetVertexCount 12 ms，而 body.GetFaces 取整个数组要 29–45 s（轻化件要先把几何
    # 全解析出来）。原来为了数面去取数组，复杂件上光这一步就几分钟——流水里 inspect
    # p99 187 s、最慢 266 s 基本都耗在这里，而且明明是要"跳过"却先付了最贵的代价。
    t_counts = time.perf_counter()
    per_body = []  # [[body, face_count, faces(真要跑时才填)]]
    face_probe = 0
    for body in bodies:
        cnt = None
        try:
            cnt = int(_value(body, "GetFaceCount"))
        except Exception:  # noqa: BLE001
            cnt = None
        if cnt is None:
            try:  # 兜底：没有计数属性时才取数组（老版本/异常实体）
                cnt = len(list(_value(body, "GetFaces") or []))
            except Exception:  # noqa: BLE001
                continue
        per_body.append([body, cnt, None])
        face_probe += cnt
    counts_ms = (time.perf_counter() - t_counts) * 1000
    if not force and face_probe > auto_face_limit:
        return {
            "ok": False,
            "skipped": True,
            "face_count": face_probe,
            "reason": "面数 %d 超过自动上限 %d：拓扑自检默认跳过（复杂件上要几十秒到几分钟）。"
                      "确实需要时传 diag=true（op 侧 force=true）；算过一次会缓存，下次同件秒回。"
                      % (face_probe, auto_face_limit),
            "hint": "diag=true",
            "timings": {"countMs": round(counts_ms, 1), "scanMs": 0.0},
        }

    # 真要跑了才取面数组（≤ auto_face_limit 时这一步才付出代价）
    t_faces = time.perf_counter()
    for item in per_body:
        try:
            item[2] = list(_value(item[0], "GetFaces") or [])
        except Exception:  # noqa: BLE001
            item[2] = []
    faces_ms = (time.perf_counter() - t_faces) * 1000
    scan_started = time.perf_counter()

    kinds = ("plane", "cylinder", "cone", "sphere", "torus", "freeform")
    counts = {k: 0 for k in kinds}
    areas = {k: 0.0 for k in kinds}
    axes = []
    cyl_radii, cone_radii, torus_major, torus_minor = [], [], [], []
    inner_loops = outer_loops = 0
    plane_inner_loops = 0
    face_total = edge_total = vertex_total = 0

    done_faces = 0
    last_log = 0.0
    for body, body_faces, faces in per_body:
        # 边/顶点也走计数属性：GetEdges/GetVertices 数组同样是数分钟级（4688 边 / 2940 顶点）
        try:
            edge_total += int(_value(body, "GetEdgeCount"))
        except Exception:  # noqa: BLE001
            try:
                edge_total += len(list(_value(body, "GetEdges") or []))
            except Exception:  # noqa: BLE001
                pass
        try:
            vertex_total += int(_value(body, "GetVertexCount"))
        except Exception:  # noqa: BLE001
            try:
                vertex_total += len(list(_value(body, "GetVertices") or []))
            except Exception:  # noqa: BLE001
                pass

        for face in faces:
            done_faces += 1
            now = time.time()
            if done_faces == 1 or now - last_log >= 2.0:
                last_log = now
                try:
                    print("inspect diag: 面 %d/%d" % (done_faces, face_probe),
                          file=sys.stderr, flush=True)
                except Exception:  # noqa: BLE001
                    pass
            face_total += 1
            area_mm2 = 0.0
            try:
                area_mm2 = float(_value(face, "GetArea") or 0.0) * 1e6
            except Exception:  # noqa: BLE001
                pass

            kind = "freeform"
            surf = None
            try:
                surf = _value(face, "GetSurface")
            except Exception:  # noqa: BLE001
                surf = None
            if surf is not None:
                for flag, label in (
                    ("IsPlane", "plane"),
                    ("IsCylinder", "cylinder"),
                    ("IsCone", "cone"),
                    ("IsSphere", "sphere"),
                    ("IsTorus", "torus"),
                ):
                    try:
                        if bool(_value(surf, flag)):
                            kind = label
                            break
                    except Exception:  # noqa: BLE001
                        continue

                # 参数读取失败不影响面型/面积统计。
                try:
                    if kind == "cylinder":
                        p = list(_value(surf, "CylinderParams"))
                        if len(p) >= 7:
                            o = [p[0] / MM, p[1] / MM, p[2] / MM]
                            d = _vunit([p[3], p[4], p[5]])
                            r = float(p[6]) / MM
                            axes.append({"origin": o, "dir": d, "radius_mm": r, "kind": kind})
                            cyl_radii.append(round(r, 3))
                    elif kind == "cone":
                        # 本机 ConeParams 实测 8 个：origin(3)+axis(3)+radius1+halfAngle；
                        # 没有 radius2（由高度与半角推出）；ConeParams2 才是 11 个。
                        p = list(_value(surf, "ConeParams"))
                        if len(p) >= 8:
                            o = [p[0] / MM, p[1] / MM, p[2] / MM]
                            d = _vunit([p[3], p[4], p[5]])
                            r1 = float(p[6]) / MM
                            axes.append({"origin": o, "dir": d,
                                         "radius_mm": r1, "kind": kind})
                            cone_radii.append(round(r1, 3))
                    elif kind == "torus":
                        p = list(_value(surf, "TorusParams"))
                        if len(p) >= 8:
                            torus_major.append(round(float(p[6]) / MM, 3))
                            torus_minor.append(round(float(p[7]) / MM, 3))
                except Exception:  # noqa: BLE001
                    pass

            counts[kind] += 1
            areas[kind] += area_mm2

            try:
                for loop in list(_value(face, "GetLoops") or []):
                    try:
                        if bool(_value(loop, "IsOuter")):
                            outer_loops += 1
                        else:
                            inner_loops += 1
                            # 柱/锥面的内环是曲面边界（如圆柱另一端），不等于孔；
                            # 只有平面上的内环才是端面孔口（通孔两端各一个）。
                            if kind == "plane":
                                plane_inner_loops += 1
                    except Exception:  # noqa: BLE001
                        continue
            except Exception:  # noqa: BLE001
                pass

    total_area = sum(areas.values())
    revolved_area = areas["cylinder"] + areas["cone"]
    revolved_ratio = (revolved_area / total_area) if total_area > 0 else 0.0
    freeform_ratio = (areas["freeform"] / total_area) if total_area > 0 else 0.0

    box = part_box_mm(doc) or {}
    size = box.get("size_mm") or [0.0, 0.0, 0.0]
    max_dim = max(size) if size else 0.0
    tol_mm = max(1.0, min(10.0, 0.005 * max_dim)) if max_dim > 0 else 1.0

    axis_groups = _cluster_axes(axes, tol_mm)
    revolved_faces = counts["cylinder"] + counts["cone"]
    axisymmetric_likely = (
        revolved_faces >= 2
        and len(axis_groups) == 1
        and revolved_ratio >= 0.45
        and freeform_ratio < 0.25
    )
    bent_likely = (
        not axisymmetric_likely
        and (len(axis_groups) >= 2 or freeform_ratio >= 0.25)
    )

    warnings: list[str] = []
    if axisymmetric_likely:
        warnings.append(
            "疑似轴对称回转体：%d 个柱/锥面共 1 条轴、回转面面积占比 %.0f%%、"
            "自由曲面占比 %.0f%%。若目标含弯曲钩身/侧向回勾/吊环，旋转建模无法表达，"
            "应改用 sweep 扫掠钩身 + 吊环凸轮廓旋转 + 组合合并（参考 local-patches.md "
            "挂钩重做任务单）。"
            % (revolved_faces, revolved_ratio * 100, freeform_ratio * 100)
        )

    def _uniq(seq, limit=12):
        out = []
        for x in seq:
            if x not in out:
                out.append(x)
        return out[:limit]

    summary = [
        "拓扑：实体 %d / 面 %d / 边 %d / 顶点 %d；面型 平面%d 圆柱%d 圆锥%d 球%d "
        "环面%d 自由曲面%d"
        % (len(bodies), face_total, edge_total, vertex_total,
           counts["plane"], counts["cylinder"], counts["cone"], counts["sphere"],
           counts["torus"], counts["freeform"]),
    ]
    if axis_groups:
        parts = []
        for g in axis_groups:
            radii = (" R=" + "/".join(str(r) for r in g["radii_mm"][:6])) if g["radii_mm"] else ""
            parts.append("%d 面%s" % (g["count"], radii))
        summary.append("柱锥轴组 %d（容差 %.1fmm）：%s"
                       % (len(axis_groups), tol_mm, "；".join(parts)))
    else:
        summary.append("柱锥轴组 0（无解析柱/锥面）")
    summary.append(
        "端面孔口(平面内环) %d、曲面边界内环 %d、外环 %d；环面 %d（可能是吊环或圆角）；"
        "回转面积占比 %.0f%%、自由曲面 %.0f%%"
        % (plane_inner_loops, inner_loops - plane_inner_loops, outer_loops,
           counts["torus"], revolved_ratio * 100, freeform_ratio * 100)
    )
    if bent_likely:
        summary.append("存在多轴柱/锥或较高自由曲面占比，可能是弯曲/扫掠/放样件（信息项，非错误）")
    summary.extend(warnings)

    result = {
        "ok": True,
        "body_count": len(bodies),
        "face_count": face_total,
        "edge_count": edge_total,
        "vertex_count": vertex_total,
        "face_types": counts,
        "area_mm2": {k: round(v, 1) for k, v in areas.items()},
        "cylinder_radii_mm": _uniq(cyl_radii),
        "cone_radii_mm": _uniq(cone_radii),
        "torus_major_radii_mm": _uniq(torus_major),
        "torus_minor_radii_mm": _uniq(torus_minor),
        "axis_groups": axis_groups,
        "axis_tol_mm": round(tol_mm, 3),
        "inner_loops": plane_inner_loops,
        "all_inner_loops": inner_loops,
        "outer_loops": outer_loops,
        "revolved_area_ratio": round(revolved_ratio, 3),
        "freeform_area_ratio": round(freeform_ratio, 3),
        "axisymmetric_likely": axisymmetric_likely,
        "bent_likely": bent_likely,
        "warnings": warnings,
        "summary": summary,
        # 分阶段耗时（2026-12-16）：出问题时不用再猜是"数面贵"还是"逐面扫贵"
        "timings": {
            "countMs": round(counts_ms, 1),
            "facesMs": round(faces_ms, 1),
            "scanMs": round((time.perf_counter() - scan_started) * 1000, 1),
        },
    }
    # 写缓存（简单 FIFO，最多 _DIAG_CACHE_MAX 条）
    try:
        _DIAG_CACHE[key] = result
        while len(_DIAG_CACHE) > _DIAG_CACHE_MAX:
            _DIAG_CACHE.pop(next(iter(_DIAG_CACHE)))
    except Exception:  # noqa: BLE001
        pass
    return result


def _template_guess(kind: str) -> str:
    import glob

    names = TEMPLATE_NAMES.get(kind, ())
    roots = [
        r"C:\ProgramData\SOLIDWORKS",
        r"C:\Users\Public\Documents\SOLIDWORKS",
    ]
    hits: list[str] = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in names:
            hits.extend(sorted(glob.glob(os.path.join(root, "*", "**", name), recursive=True)))
    return hits[0] if hits else ""


def default_template(sw, kind: str) -> str:
    """先问 SW 自己的默认模板设置，再按安装目录里的模板文件名兜底。"""
    pref = PREF_DEFAULT_TEMPLATE.get(kind)
    if pref is not None:
        try:
            path = str(_value(sw, "GetUserPreferenceStringValue", pref) or "")
        except Exception:  # noqa: BLE001
            path = ""
        if path and os.path.isfile(path):
            return path
    return _template_guess(kind)


def new_document(sw, kind: str = "part", template: str = "") -> dict[str, Any]:
    """用 SW 模板新建一个空文档并激活它。不保存、不覆盖任何文件。"""
    kind = (kind or "part").strip().lower()
    if kind not in PREF_DEFAULT_TEMPLATE:
        raise SwError(f"BAD_REQUEST：type 只能是 part / assembly / drawing，收到 {kind!r}")
    given = (template or "").strip()
    if given:
        if not os.path.isfile(given):
            raise SwError(f"FILE_NOT_FOUND：模板不存在 {given}")
        tpl = given
    else:
        tpl = default_template(sw, kind)
        if not tpl:
            raise SwError(
                f"FILE_NOT_FOUND：找不到 {kind} 模板。请在 SW 里设置默认模板，"
                "或直接传 template（.prtdot/.asmdot 的全路径）"
            )
    doc = _value(sw, "NewDocument", tpl, 0, 0, 0)
    if doc is None:
        raise SwError(f"OPEN_FAILED：SW 没能用模板新建文档（{tpl}）")
    return {
        "ok": True,
        "kind": kind,
        "template": tpl,
        "title": doc_title(doc),
        "path": doc_path(doc),
        "type": DOC_TYPE_NAMES.get(_doc_type(doc), "未知"),
        "untitled": not doc_path(doc),
    }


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


def _body_center_mm(doc) -> tuple[float, float, float]:
    """实体包围盒中心（毫米）。只用来决定"射线从哪边射入"，不参与精度断言。"""
    try:
        box = part_box_mm(doc) or {}
        lo, hi = box.get("min_mm"), box.get("max_mm")
        if lo and hi:
            return tuple((float(l) + float(h)) / 2.0 for l, h in zip(lo[:3], hi[:3]))
    except Exception:  # noqa: BLE001
        pass
    return (0.0, 0.0, 0.0)


def _local_body_center_mm(doc, pt) -> tuple[float, float, float]:
    """含 pt / 离 pt 最近的实体包围盒中心（毫米）。

    多实体文档里射线起点方向必须按"本件"中心算：用整文档包围盒中心时，
    目标点在另一件眼里位于体内，起点会落进实体内部 → SelectByRay 命中错边或漏选
    （2026-12-21 金样本合验实测：G08 圆角/倒角随其它实体位置漂移 107 mm³）。
    IBody2.GetBodyBox 返回 [xmin,ymin,zmin,xmax,ymax,zmax]，单位米。
    """
    best = None
    try:
        bodies = _value(doc, "GetBodies2", 0, False) or []
    except Exception:  # noqa: BLE001
        bodies = []
    for body in bodies:
        try:
            bb = list(_value(body, "GetBodyBox") or [])
        except Exception:  # noqa: BLE001
            continue
        if len(bb) < 6:
            continue
        lo = [float(x) / MM for x in bb[:3]]
        hi = [float(x) / MM for x in bb[3:6]]
        dsq = sum(max(lo[i] - pt[i], 0.0, pt[i] - hi[i]) ** 2 for i in range(3))
        if best is None or dsq < best[0]:
            best = (dsq, [(lo[i] + hi[i]) / 2.0 for i in range(3)])
    if best is not None:
        return tuple(best[1])
    return _body_center_mm(doc)


def _pick_by_ray(doc, point_mm, type_wanted: int = 1, append: bool = False,
                 offset_mm: float = 5.0, radius_mm: float = 1.0, mark: int = 0) -> bool:
    """从**实体外部**朝 point_mm 打一条拾取射线，选中命中面/边。

    2026-12-10 修（金样本 G09/G10 逼出来的三处错）：
      ① 调用对象错了：`SelectionManager.SelectByRay` 在本机后期绑定下直接
         AttributeError，能工作的是 `doc.Extension.SelectByRay`；
      ② 参数个数错了：Extension 版是 11 参（…, Radius, TypeWanted, Append,
         Mark, Option），旧实现按 13 参调，异常被 `break` 吞成"一条边都没选中"；
      ③ **射线起点不能落在实体内部**：起点在体内时 SW 会返回离它最近的任意
         一条边，实测 4 条射线里第一条命中了对角那条，圆角只倒出 3 条
         （V=31678.097 而不是 31570.796）。改成从包围盒中心的反方向、偏出
         实体 5 mm 再射回来，4 条竖边各中一条。
    TypeWanted: 1=边、2=面。
    """
    pt = [float(v) for v in point_mm][:3] + [0.0] * (3 - len(point_mm[:3]))
    c = _local_body_center_mm(doc, pt)
    vec = [pt[0] - c[0], pt[1] - c[1], pt[2] - c[2]]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    unit = [v / norm for v in vec]
    if norm < 1e-6:                      # 点就在中心：默认沿 +Z 射回来
        unit = [0.0, 0.0, 1.0]
    origin = [pt[i] + unit[i] * float(offset_mm) for i in range(3)]
    try:
        return bool(doc.Extension.SelectByRay(
            origin[0] * MM, origin[1] * MM, origin[2] * MM,
            -unit[0], -unit[1], -unit[2],
            float(radius_mm) * MM, int(type_wanted), bool(append), int(mark), 0))
    except Exception:  # noqa: BLE001
        return False


def _picked_objects(doc) -> list:
    """当前选择集里的对象（1-based 索引，第二个参数 -1 = 所有类型）。"""
    out = []
    try:
        n = int(_value(doc.SelectionManager, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        return out
    for i in range(1, n + 1):
        try:
            obj = _value(doc.SelectionManager, "GetSelectedObject6", i, -1)
        except Exception:  # noqa: BLE001
            obj = None
        if obj is not None:
            out.append(obj)
    return out


def base_planes(doc) -> list[tuple[str, Any]]:
    return [(name, feat) for name, kind, feat in tree_items(doc) if kind == "RefPlane"]


def base_plane_feats(doc, limit: int = 3) -> list[tuple[str, Any]]:
    """只走**顶层**链、凑够 limit 个基准面就停的 base_planes。

    `tree_items` 会把整棵树（含「实体」「曲面实体」文件夹的子特征）读一遍，
    螺旋线在场时一次实测 40–300 s；而三个标准基准面就挂在树的最前面，
    读几个节点就够。2026-12-10 建螺旋线后再开草图就卡在这里。
    """
    out: list[tuple[str, Any]] = []
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    guard = 0
    while feat is not None and len(out) < limit and guard < 64:
        guard += 1
        try:
            kind = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "RefPlane":
            try:
                out.append((str(_value(feat, "Name")), feat))
            except Exception:  # noqa: BLE001
                pass
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def plane_mode(name: str) -> str:
    """把任何语言的基准面名归一成 front/top/right。

    必须按"名字里包含"来判：_pick_plane 返回的是树里的真实名（中文模板下是
    「上视基准面」），不是 short key。早先 _project_entities 只认 top/上视，
    拿到「上视基准面」就落到 front 分支，矩形被压成一条线（y 全 0），
    草图没有封闭轮廓 → 拉伸静默返回 None。这是 0.3.0 考题第一个 FAIL 的根因。
    """
    key = (name or "").strip().lower()
    if key in ("front", "前视", "前", "front plane"):
        return "front"
    if key in ("top", "上视", "上", "俯视", "top plane"):
        return "top"
    if key in ("right", "右视", "右", "right plane"):
        return "right"
    if "上视" in key or "top" in key or "俯视" in key:
        return "top"
    if "右视" in key or "right" in key:
        return "right"
    if "前视" in key or "front" in key:
        return "front"
    return "front"


def _pick_plane(doc, on: str):
    """on: front/top/right（任何语言的模板都认）或基准面自己的名字。

    返回 (名字, 特征对象)。**名字走不通时不读树**：直接返回特征对象 None，
    由 `select_plane` 用 SelectByID2 按名字选（螺旋线在场时读树 100 s+）。
    """
    key = (on or "front").strip().lower()
    by_key = {"front": 0, "top": 1, "right": 2, "前视": 0, "上视": 1, "右视": 2}
    if key in by_key:
        planes = base_plane_feats(doc, limit=3)
        if not planes:
            raise SwError("COM_NULL：这个零件里没有基准面")
        idx = by_key[key]
        if idx >= len(planes):
            raise SwError(f"COM_NULL：找不到第 {idx + 1} 个基准面")
        return planes[idx]
    return (str(on).strip(), None)


def insert_axis(doc, refs=None) -> dict[str, Any]:
    """两个基准面求交生成基准轴，供 `ref_plane_angle` 绕轴转面用。

    为什么要有这条：`ref_plane_angle` 要求传 `axis`（基准轴名），
    但新建零件里一根轴都没有，`SelectByID2('基准轴1','AXIS')` 直接 SELECT_FAILED。
    而"任意角度下刀"又只有绕轴转面这一条稳路（曲线垂直面上建出来的是
    **3D 草图**，不能当拉伸/切除轮廓用——`FeatureCut4` 直接 COM_NULL），
    所以必须先能把轴建出来。默认 上视 × 右视，得到沿 +Z 的 基准轴1。
    """
    _require_part(doc, "基准轴")
    refs = list(refs or ["top", "right"])
    if len(refs) != 2:
        raise SwError("BAD_REQUEST：基准轴需要两个基准面，例如 [\"top\", \"right\"]")
    _clear_selection(doc)
    n0, f0 = _pick_plane(doc, refs[0])
    if not select_plane(doc, n0, f0):
        raise SwError(f"COM_ERROR：选不中基准面 {n0!r}")
    n1, f1 = _pick_plane(doc, refs[1])
    second = False
    if f1 is not None:
        try:
            second = bool(f1.Select2(True, 1))
        except Exception:  # noqa: BLE001
            second = False
    if not second:
        second = select_by_id2(doc, n1, "PLANE", True, mark=1)
    if not second:
        _clear_selection(doc)
        raise SwError(f"COM_ERROR：选不中第二个基准面 {n1!r}")
    axis = doc.InsertAxis2(True)
    _clear_selection(doc)
    if not axis:
        raise SwError("COM_NULL：InsertAxis2 没生成基准轴（两面是否平行/重合？）")
    # 2026-12-15 修：InsertAxis2 只回 bool，但名字**不能写死** "基准轴1"——
    # 第二根轴 SW 实际命名 "基准轴2"，写死会让调用方的 plane(axis=...) 绕错轴。
    # 实测代价（#5 镂空球径向钻孔）：第二带的旋转面转成了绕 Y 轴的水平面，
    # 偏移出的切平面不与球面相交，FeatureCut4 四次全 COM_NULL。
    axis_name = ""
    try:
        last = _value(doc.Extension, "GetLastFeatureAdded")
        if last is not None:
            nm = str(_value(last, "Name") or "")
            if nm.startswith("基准轴"):
                axis_name = nm
    except Exception:  # noqa: BLE001
        axis_name = ""
    if not axis_name:
        try:
            for nm2, kind2, _f2 in tree_items(doc):
                if str(kind2) == "RefAxis" or str(nm2).startswith("基准轴"):
                    axis_name = str(nm2)
        except Exception:  # noqa: BLE001
            axis_name = ""
    return {"ok": True, "name": axis_name or "基准轴1", "refs": [n0, n1],
            "nameVerified": bool(axis_name)}


def select_plane(doc, name: str, feat=None) -> bool:
    """选中基准面：有特征对象就先 Select2，失败再退回按名字 SelectByID2。

    本机偶发窗口/命令状态让 RefPlane.Select2 回 False（同一时刻
    SelectByID2(name,"PLANE") 正常）；仅试特征对象会误报选不中基准面，
    所以保留名字兜底。
    """
    if feat is not None:
        if _select(feat):
            return True
    return select_by_id2(doc, name, "PLANE", False)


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


def _circumcircle_mm(p1, p2, p3) -> tuple[float, float, float]:
    """三点外接圆，返回 (cx, cy, r)（mm）。三点共线抛 BAD_REQUEST。"""
    x1, y1, _ = _xy(p1)
    x2, y2, _ = _xy(p2)
    x3, y3, _ = _xy(p3)
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-9:
        raise SwError("BAD_REQUEST：三点共线，无法确定圆（三点圆要求三点不共线）")
    s1 = x1 * x1 + y1 * y1
    s2 = x2 * x2 + y2 * y2
    s3 = x3 * x3 + y3 * y3
    cx = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    cy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    r = math.hypot(x1 - cx, y1 - cy)
    if not math.isfinite(r) or r <= 1e-9:
        raise SwError("BAD_REQUEST：三点圆半径非法（点可能重合）")
    return cx, cy, r


def _arc_ccw(p_from, p_through, p_to) -> int:
    """三点弧的走向：through 落在 from→to 的逆时针弧段上返回 +1，否则 -1。"""
    cx, cy, _ = _circumcircle_mm(p_from, p_through, p_to)

    def ang(p) -> float:
        x, y, _ = _xy(p)
        return math.degrees(math.atan2(y - cy, x - cx)) % 360.0

    ccw_t = (ang(p_through) - ang(p_from)) % 360.0
    ccw_e = (ang(p_to) - ang(p_from)) % 360.0
    if ccw_t <= 1e-9 and ccw_e >= 359.999:
        return -1
    return 1 if ccw_t < ccw_e else -1


def _rect_corners_center_mm(center, corner) -> list[tuple[float, float, float]]:
    """中心矩形：center 为中心、corner 为一个顶点（轴对齐），返回 4 角点（逆时针）。"""
    cx, cy, cz = _xy(center)
    kx, ky, _ = _xy(corner)
    hx, hy = abs(kx - cx), abs(ky - cy)
    if hx <= 1e-9 or hy <= 1e-9:
        raise SwError("BAD_REQUEST：中心矩形的角点不能与中心重合（宽/高为 0）")
    return [
        (cx - hx, cy - hy, cz),
        (cx + hx, cy - hy, cz),
        (cx + hx, cy + hy, cz),
        (cx - hx, cy + hy, cz),
    ]


def _rect_corners_3pt_mm(p1, p2, p3) -> list[tuple[float, float, float]]:
    """三点角矩形：p1→p2 为一条边，p3 只决定垂直宽度（投影到边法向）。

    与 SW「3 点矩形」一致：第三点不必是角点，其在边法向上的投影距离才是宽度。
    返回 p1,p2,p2+w·n,p1+w·n（逆时针/顺时针由 p3 所在侧决定）。
    """
    x1, y1, z1 = _xy(p1)
    x2, y2, _ = _xy(p2)
    x3, y3, _ = _xy(p3)
    ux, uy = x2 - x1, y2 - y1
    length = math.hypot(ux, uy)
    if length <= 1e-9:
        raise SwError("BAD_REQUEST：三点矩形前两点重合，边长为 0")
    nx, ny = -uy / length, ux / length
    w = (x3 - x1) * nx + (y3 - y1) * ny
    if abs(w) <= 1e-9:
        raise SwError("BAD_REQUEST：三点矩形第三点落在边线上，宽度为 0")
    wx, wy = w * nx, w * ny
    return [
        (x1, y1, z1),
        (x2, y2, z1),
        (x2 + wx, y2 + wy, z1),
        (x1 + wx, y1 + wy, z1),
    ]


def _rectangle_corners_mm(raw: dict[str, Any]) -> list[tuple[float, float, float]]:
    """统一矩形入参，返回 4 个角点（mm，草图局部系）。

    三种画法：
      1) corner + opposite：两角点轴对齐（旧契约）；
      2) center + corner：中心矩形（轴对齐）；
      3) points=[p1,p2,p3]：三点角矩形（可旋转）。
    """
    pts = raw.get("points")
    if pts is not None:
        if not isinstance(pts, (list, tuple)) or len(pts) != 3:
            raise SwError("BAD_REQUEST：三点矩形需要 points 恰好 3 个点")
        return _rect_corners_3pt_mm(pts[0], pts[1], pts[2])
    if raw.get("center") is not None and raw.get("corner") is not None:
        return _rect_corners_center_mm(raw["center"], raw["corner"])
    if raw.get("corner") is not None and raw.get("opposite") is not None:
        a = _xy(raw["corner"])
        b = _xy(raw["opposite"])
        if abs(b[0] - a[0]) <= 1e-9 or abs(b[1] - a[1]) <= 1e-9:
            raise SwError("BAD_REQUEST：矩形两角点不能共线（宽或高为 0）")
        return [
            (a[0], a[1], a[2]),
            (b[0], a[1], a[2]),
            (b[0], b[1], b[2]),
            (a[0], b[1], b[2]),
        ]
    raise SwError(
        "BAD_REQUEST：rectangle 需要 corner+opposite、center+corner，"
        "或 points 三个点"
    )


# 方向 A（退化轮廓与离面坐标防护）：只在明确命中 front/top/right 关键字时启用，
# 基准面1/螺旋线轮廓面等自定义面沿用旧口径，不猜朝向。
_PLANE_DROP_AXIS = {"front": 2, "top": 1, "right": 0}       # 被丢弃的模型轴索引 (x,y,z)
_PLANE_AXIS_NAME = {"front": "z", "top": "y", "right": "x"}
_PLANE_CN = {"front": "前视基准面", "top": "上视基准面", "right": "右视基准面"}
_PLANE_HINT = {
    "front": "前视基准面 z=0，请写 [x, y, 0] 或 2D [u, v]（落点 (u, v, 0)）",
    "top": "上视基准面 y=0，请写 [x, 0, z] 或 2D [u, v]（落点 (u, 0, +v)）",
    "right": "右视基准面 x=0，请写 [0, y, z] 或 2D [u, v]（落点 (0, u, +v)）",
}
_OFF_PLANEeps_MM = 1e-3    # 1 µm
_DEGENERATEeps_MM = 1e-3   # 1 µm（= 1e-6 m）


def _plane_keyword(name: str) -> str | None:
    """命中 front/top/right（含中文别名）才返回键，认不出返回 None。

    与 plane_mode 同口径，但 plane_mode 对认不出的名字一律回落 front；
    两道新校验不能用这个回落值去猜朝向（基准面1 的法向未知）。
    """
    key = (name or "").strip().lower()
    if key in ("front", "前视", "前", "front plane"):
        return "front"
    if key in ("top", "上视", "上", "俯视", "top plane"):
        return "top"
    if key in ("right", "右视", "右", "right plane"):
        return "right"
    if "上视" in key or "top" in key or "俯视" in key:
        return "top"
    if "右视" in key or "right" in key:
        return "right"
    if "前视" in key or "front" in key:
        return "front"
    return None


def _collinear_2d(pts: list[list[float]], eps: float) -> bool:
    """全部点是否共线（用点到首两点连线的垂距判，单位 mm）。"""
    a, b = pts[0], pts[1]
    ab = (b[0] - a[0], b[1] - a[1])
    lab = math.hypot(*ab)
    if lab <= eps:
        return True
    for p in pts[2:]:
        ap = (p[0] - a[0], p[1] - a[1])
        if abs(ab[0] * ap[1] - ab[1] * ap[0]) / lab > eps:
            return False
    return True


def _check_degenerate(item: dict[str, Any], mode: str) -> None:
    """投影后的图元是否已退化；退化就抛 DEGENERATE_PROFILE，绝不进 SW 建草图。"""
    kind = str(item.get("type", "")).strip().lower()
    eps = _DEGENERATEeps_MM

    def pts2(*fields: str) -> list[list[float]]:
        out: list[list[float]] = []
        for f in fields:
            v = item.get(f)
            if isinstance(v, (list, tuple)) and len(v) >= 2:
                out.append([float(v[0]), float(v[1])])
        return out

    def fail(pts: list[list[float]]) -> None:
        raise SwError(
            f"DEGENERATE_PROFILE：{kind} 在投影后退化（2D 点 {pts}），"
            f"SW 会丢弃空草图。{_PLANE_HINT[mode]}"
        )

    if kind == "rectangle":
        if isinstance(item.get("points"), (list, tuple)) and len(item["points"]) == 3:
            p = item["points"]
            try:
                x1, y1 = float(p[0][0]), float(p[0][1])
                x2, y2 = float(p[1][0]), float(p[1][1])
                x3, y3 = float(p[2][0]), float(p[2][1])
                ux, uy = x2 - x1, y2 - y1
                L = math.hypot(ux, uy)
                w = abs((x3 - x1) * (-uy / L) + (y3 - y1) * (ux / L)) if L > eps else 0.0
                if L <= eps or w <= eps:
                    fail([[x1, y1], [x2, y2], [x3, y3]])
            except (TypeError, ValueError, IndexError):
                fail([])
        elif item.get("center") is not None and item.get("corner") is not None:
            c, k = item["center"], item["corner"]
            if abs(float(k[0]) - float(c[0])) < eps or abs(float(k[1]) - float(c[1])) < eps:
                fail([[float(c[0]), float(c[1])], [float(k[0]), float(k[1])]])
        else:
            pts = pts2("corner", "opposite")
            if len(pts) == 2 and (abs(pts[0][0] - pts[1][0]) < eps
                                  or abs(pts[0][1] - pts[1][1]) < eps):
                fail(pts)
    elif kind == "circle":
        if isinstance(item.get("points"), (list, tuple)) and len(item["points"]) == 3:
            p = item["points"]
            try:
                x1, y1 = float(p[0][0]), float(p[0][1])
                x2, y2 = float(p[1][0]), float(p[1][1])
                x3, y3 = float(p[2][0]), float(p[2][1])
                area2 = abs((x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1))
                if area2 <= eps:
                    fail([[x1, y1], [x2, y2], [x3, y3]])
            except (TypeError, ValueError, IndexError):
                fail([])
        elif item.get("through") is not None and item.get("center") is not None:
            c, t = item["center"], item["through"]
            if math.hypot(float(t[0]) - float(c[0]),
                          float(t[1]) - float(c[1])) <= eps:
                fail([[float(c[0]), float(c[1])], [float(t[0]), float(t[1])]])
        else:
            pts = pts2("center")
            r, d = item.get("radius"), item.get("diameter")
            radius = float(r) if r is not None else (float(d) / 2.0 if d is not None else None)
            if radius is None or radius <= eps:
                fail(pts)
    elif kind == "line" or kind == "centerline":
        pts = pts2("from", "to")
        if len(pts) == 2 and math.dist(pts[0], pts[1]) < eps:
            fail(pts)
    elif kind == "ellipse":
        if raw_center := item.get("center"):
            c = [float(raw_center[0]), float(raw_center[1])]
            if item.get("major_point") is not None and item.get("minor_point") is not None:
                try:
                    mp = [float(item["major_point"][0]), float(item["major_point"][1])]
                    np = [float(item["minor_point"][0]), float(item["minor_point"][1])]
                    a = math.hypot(mp[0] - c[0], mp[1] - c[1])
                    b = math.hypot(np[0] - c[0], np[1] - c[1])
                    cross = abs((mp[0] - c[0]) * (np[1] - c[1])
                                - (mp[1] - c[1]) * (np[0] - c[0]))
                    if a <= eps or b <= eps or cross <= eps:
                        fail([c, mp, np])
                except (TypeError, ValueError, IndexError):
                    fail([c])
            else:
                a_val = item.get("major_radius", item.get("a"))
                b_val = item.get("minor_radius", item.get("b"))
                if a_val is None or b_val is None:
                    fail([c])
                try:
                    if float(a_val) <= eps or float(b_val) <= eps:
                        fail([c])
                except (TypeError, ValueError):
                    fail([c])
        else:
            fail([])
    elif kind == "polyline":
        raw_pts = item.get("points") or []
        pts = [[float(p[0]), float(p[1])] for p in raw_pts
               if isinstance(p, (list, tuple)) and len(p) >= 2]
        # 开放多段线是合法图元（扫掠路径、构造线），退化只认零长；
        # 「点数不足 3 / 全部共线」只对闭合多段线成立（闭合共线 = 零面积）。
        # 2026-12-12 修正：早先不分闭合一律按 len < 3 拦，会把直线扫掠路径误杀。
        if item.get("closed", True):
            if len(pts) < 3 or _collinear_2d(pts, eps):
                fail(pts)
        elif len(pts) < 2 or all(math.dist(pts[i], pts[i + 1]) < eps
                                 for i in range(len(pts) - 1)):
            fail(pts)


def _project_entities(entities: list[dict[str, Any]], on: str) -> list[dict[str, Any]]:
    """把模型空间 mm 点投影到草图平面的 2D 坐标。

    SW 的草图 API 收的是草图局部坐标，不是模型坐标。基准面草图里：
      front（z=0）→ 局部 (x, y)；top（y=0）→ 局部 (x, z)；right（x=0）→ 局部 (y, z)。
    不投影的话，top 面上 [x,0,z] 的两个点 y 都是 0，CreateCornerRectangle
    会退化成一条线，SW 直接丢弃空草图 —— 表现就是"草图退出后特征树里没看到新草图"。

    方向 A：命中 front/top/right 关键字时，先做两道纯计算校验（不碰 COM）：
      1) 3D 点若落在平面外（被丢弃的轴 ≠ 0）→ POINT_OFF_PLANE；
      2) 投影后退化（零长边/零半径/全共线）→ DEGENERATE_PROFILE。
    """
    key = plane_mode(on)
    if key in ("top", "上视", "上"):
        mode = "top"
    elif key in ("right", "右视", "右"):
        mode = "right"
    else:
        mode = "front"
    strict = _plane_keyword(on) is not None

    def proj(p, raw=None):
        vals = [float(v) for v in p]
        if len(vals) == 3 and strict:
            axis = _PLANE_DROP_AXIS[mode]
            if abs(vals[axis]) > _OFF_PLANEeps_MM:
                shown = raw if raw is not None else p
                raise SwError(
                    f"POINT_OFF_PLANE：点 {shown} 不在{_PLANE_CN[mode]}上"
                    f"（{_PLANE_AXIS_NAME[mode]}={vals[axis]} mm ≠ 0）。{_PLANE_HINT[mode]}"
                )
        if len(vals) == 2:
            # 2 维输入按"草图平面内的 (u, v)"解释，不是模型 (x, y)。
            # 2026-12-10 实测：旧实现把 2 维点当模型坐标，top 面只取 (x, -z)，
            # 点的第二分量（用户本来想当"平面内的另一个方向"）被当成法向丢掉，
            # 两个点投影后重合 → 零长度 → SW 判空草图直接丢弃，
            # 报错就是"草图退出后特征树里没看到新草图"。半径/长度全退化的 top 矩形同源。
            u, v = vals
            if mode == "top":
                return [u, -v, 0.0]
            if mode == "right":
                return [-v, u, 0.0]
            return [u, v, 0.0]
        x, y, z = (vals + [0.0, 0.0, 0.0])[:3]
        if mode == "top":
            # 上视基准面的草图局部 Y 轴指向模型 -Z（实测：输入 z=80 的矩形，
            # 拉伸后包围盒是 z -80..0）。要保证"输入模型坐标 = 得到模型坐标"，
            # 这里必须取反，否则所有按 z 正方向给的点（孔心、边、面）都会打在实体外。
            return [x, -z, 0.0]
        if mode == "right":
            # 右视基准面的局部 X 轴指向模型 -Z、局部 Y 轴指向模型 +Y
            # （实测：输入 corner[0,0,0] opposite[0,30,40]，拉伸后包围盒是
            # y 0..40、z -30..0——即 30 落到了 z 上、40 落到了 y 上）。
            # 因此 (u,v) = (-z, y) 才保证"输入模型坐标 = 得到模型坐标"。
            return [-z, y, 0.0]
        return [x, y, 0.0]

    out = []
    for raw in entities:
        if not isinstance(raw, dict):
            out.append(raw)
            continue
        item = dict(raw)
        for field in ("from", "to", "through", "corner", "opposite", "center", "point",
                      "major_point", "minor_point"):
            if field in item and isinstance(item[field], (list, tuple)):
                item[field] = proj(item[field], raw.get(field))
        if "points" in item:
            item["points"] = [proj(p, p) for p in item["points"]]
        if strict:
            _check_degenerate(item, mode)
        out.append(item)
    return out


def _project_entities_via_transform(entities: list[dict[str, Any]], mat16) -> list[dict[str, Any]]:
    """用真实草图变换把模型 mm 点转成草图局部坐标（自定义基准面专用）。

    2026-12-14 修：`_project_entities` 只认 front/top/right 关键字，落在
    「基准面1」这类偏移面上会退回 front 分支（取 x,y）。这一件上就出过事：
    草图三点全在 x=24，投影后 u 全是 24 → 矩形塌成两条 12 mm 线，退出草图
    看着有轮廓，拉伸报 `COM_NULL`，白建一件。

    这里走和 `sketch_on_face` 同一条路子（`_model_to_sketch_local`），
    代价是必须先进草图才拿得到 ModelToSketchTransform；失败由调用方
    退出草图 + 回滚半成品特征（`sketch()` 里本来就有这套兜底）。
    2 维输入仍按「已经在草图平面里的 (u, v)」原样透传。
    """
    out: list[dict[str, Any]] = []
    for raw in entities:
        if not isinstance(raw, dict):
            out.append(raw)
            continue
        item = dict(raw)
        for field in ("from", "to", "through", "corner", "opposite", "center", "point",
                      "major_point", "minor_point"):
            if field in item and isinstance(item[field], (list, tuple)):
                vals = item[field]
                if len(vals) == 2:
                    item[field] = [float(v) for v in vals] + [0.0]
                    continue
                vals = [float(v) for v in vals] + [0.0] * (3 - len(vals))
                item[field] = _model_to_sketch_local(mat16, [vals[:3]])[0]
        if "points" in item:
            pts = []
            for p in item["points"]:
                vals = [float(v) for v in p]
                if len(vals) == 2:
                    pts.append([vals[0], vals[1], 0.0])
                else:
                    vals = vals + [0.0] * (3 - len(vals))
                    pts.append(_model_to_sketch_local(mat16, [vals[:3]])[0])
            item["points"] = pts
        out.append(item)
    return out


def _line_endpoint_m(raw: dict[str, Any], a_m: tuple[float, float, float],
                    kind: str) -> tuple[float, float, float]:
    """直线/构造线终点（米，草图局部系）。

    两种写法二选一：
      1) 两点式：from + to；
      2) 极坐标式：from + length(mm) + angle_deg（相对草图 +X 轴，逆时针为正）。
    角度在「投影后的草图局部坐标」里解释，因此 front/top/right 与面上草图都一致：
    调用方必须先把 from 投影成草图局部坐标再进来。
    """
    to = raw.get("to")
    length = raw.get("length")
    angle = raw.get("angle_deg")
    if to is not None:
        if length is not None or angle is not None:
            raise SwError(
                f"BAD_REQUEST：{kind} 不能同时给 to 和 length/angle_deg，二选一"
            )
        return _point(to)
    if length is None or angle is None:
        raise SwError(
            f"BAD_REQUEST：{kind} 需要 to，或 from + length + angle_deg"
        )
    try:
        length_mm = float(length)
        theta = math.radians(float(angle))
    except (TypeError, ValueError) as exc:
        raise SwError(
            f"BAD_REQUEST：length/angle_deg 必须是数字（mm/度），"
            f"收到 length={length!r} angle_deg={angle!r}"
        ) from exc
    if not math.isfinite(length_mm) or length_mm <= 0:
        raise SwError(f"BAD_REQUEST：length 必须为正数（mm），收到 {length!r}")
    if not math.isfinite(theta):
        raise SwError(f"BAD_REQUEST：angle_deg 必须为有限角度，收到 {angle!r}")
    return (
        a_m[0] + length_mm * MM * math.cos(theta),
        a_m[1] + length_mm * MM * math.sin(theta),
        a_m[2],
    )


def _draw_entities_raw(sm, entities: list[dict[str, Any]]):
    """画草图实体。

    返回 (counts, entity_segments)：
      counts           各类型计数（旧契约）；
      entity_segments  与 entities 等长的列表，每项是该逻辑实体创建出的
                       草图段 COM 对象列表（rectangle=4、polyline=N，其余=1；
                       point 是草图点对象，不是 SKETCHSEGMENT）。
    约束（constraints）按 entities 下标引用，所以必须保留段对象。
    """
    counts: dict[str, int] = {}
    entity_segments: list[list[Any]] = []
    if not entities:
        raise SwError("BAD_REQUEST：sketch 步骤至少要有一个 entities")
    for raw in entities:
        if not isinstance(raw, dict):
            raise SwError(f"BAD_REQUEST：entities 里每一项都必须是对象，收到 {raw!r}")
        kind = str(raw.get("type", "")).strip().lower()
        segs: list[Any] = []
        if kind == "line":
            a = _point(raw.get("from"))
            b = _line_endpoint_m(raw, a, "line")
            seg = sm.CreateLine(*a, *b)
            if seg is not None:
                segs.append(seg)
        elif kind == "centerline":
            a = _point(raw.get("from"))
            b = _line_endpoint_m(raw, a, "centerline")
            seg = sm.CreateCenterLine(*a, *b)
            if seg is not None:
                segs.append(seg)
        elif kind == "rectangle":
            # 统一拆成 4 条 line：corner+opposite / center+corner / 三点矩形。
            # 历史教训：CreateCornerRectangle 直接调用在个别状态下能进特征树，
            # 但经 sketch() 的 corner 画法会静默失败（草图无封闭轮廓），故固定 line。
            corners = _rectangle_corners_mm(raw)
            for i in range(4):
                p = _point(corners[i])
                q = _point(corners[(i + 1) % 4])
                seg = sm.CreateLine(*p, *q)
                if seg is not None:
                    segs.append(seg)
        elif kind == "circle":
            if raw.get("points") is not None:
                pts = raw["points"]
                if not isinstance(pts, (list, tuple)) or len(pts) != 3:
                    raise SwError("BAD_REQUEST：三点圆需要 points 恰好 3 个点")
                cx_mm, cy_mm, r_mm = _circumcircle_mm(pts[0], pts[1], pts[2])
                cz_mm = _xy(pts[0])[2]
            elif raw.get("center") is not None and raw.get("through") is not None:
                cx_mm, cy_mm, cz_mm = _xy(raw["center"])
                tx, ty, _ = _xy(raw["through"])
                r_mm = math.hypot(tx - cx_mm, ty - cy_mm)
                if r_mm <= 1e-9:
                    raise SwError("BAD_REQUEST：圆心与圆周点重合，半径为 0")
            else:
                if raw.get("diameter") is not None:
                    r_mm = float(raw["diameter"]) / 2.0
                elif raw.get("radius") is not None:
                    r_mm = float(raw["radius"])
                else:
                    raise SwError(
                        "BAD_REQUEST：circle 需要 radius/diameter、"
                        "center+through，或 points 三个点"
                    )
                if r_mm <= 0:
                    raise SwError("BAD_REQUEST：圆的直径/半径必须大于 0")
                cx_mm, cy_mm, cz_mm = _xy(raw["center"])
            cx, cy, cz = cx_mm * MM, cy_mm * MM, cz_mm * MM
            seg = sm.CreateCircle(cx, cy, cz, cx + r_mm * MM, cy, cz)
            if seg is not None:
                segs.append(seg)
        elif kind == "arc":
            # 2026-12-14 三层坑，逐层挖出来的（复现脚本 work/probe_arc_*.py）：
            # ① Create3PointArc(from, to, through) 的第三点会被丢掉 —— 弦长 10、矢高 0.5/1/3
            #    都建出同一个 90° 弧（弧长 11.1070 = 弦长×1.1107，半径被钉成 弦长/√2）。
            # ② 正解是 10 参 CreateArc(圆心, 起点, 终点, 方向)，本例型库里那个 4 参
            #    CreateArc(P1,P2,P3,Dir) 是旧版签名，按 4 个 VARIANT 数组传会「类型不匹配」；
            #    CreateArc2 在 SW2024 动态派发里根本没有（按名和按 dispid 都「找不到成员」）。
            # ③ 光换 API 还不够：SW 的草图推理会在退出草图时把弧终点吸附到「起点−90°」
            #    （弦长 10、矢高 3 的 123.9° 弧没事，87.2° 弧被改成 90°）。用 AddToDB=True
            #    关掉推理后端点不再动，弧长 11.035 对上解析 11.0345。
            a, b = _point(raw.get("from")), _point(raw.get("to"))
            through = _point(raw.get("through"))
            ccx, ccy, _cr = _circumcircle_mm(raw.get("from"), raw.get("through"),
                                             raw.get("to"))
            ccw = _arc_ccw(raw.get("from"), raw.get("through"), raw.get("to"))
            prev_db = None
            try:  # 关推理，避免 SW 改弧（读到就拿去还原，读不到就算了）
                prev_db = sm.AddToDB
                sm.AddToDB = True
            except Exception:  # noqa: BLE001
                prev_db = None
            try:
                seg = sm.CreateArc(ccx * MM, ccy * MM, a[2], *a, *b, ccw)
            finally:
                if prev_db is not None:
                    try:
                        sm.AddToDB = prev_db
                    except Exception:  # noqa: BLE001
                        pass
            if seg is None:  # 兜底：三点弧（形状可能被 SW 改，至少有图元）
                seg = sm.Create3PointArc(*a, *b, *through)
            if seg is not None:
                segs.append(seg)
        elif kind == "ellipse":
            # SW2024 实测（2026-12-19，测试件 几何图元_五形_01）：
            # CreateEllipse2 在动态派发里不存在；9 参 CreateEllipse(中心, 长轴端点, 短轴端点)
            # 可用且返回 SketchSegment。三个点都是草图局部绝对坐标（不是向量）。
            if raw.get("center") is None:
                raise SwError("BAD_REQUEST：ellipse 需要 center")
            cx_mm, cy_mm, cz_mm = _xy(raw["center"])
            if raw.get("major_point") is not None and raw.get("minor_point") is not None:
                mx, my, _ = _xy(raw["major_point"])
                nx, ny, _ = _xy(raw["minor_point"])
                ax, ay = mx - cx_mm, my - cy_mm
                bx, by = nx - cx_mm, ny - cy_mm
            else:
                a_val = raw.get("major_radius", raw.get("a"))
                b_val = raw.get("minor_radius", raw.get("b"))
                if a_val is None or b_val is None:
                    raise SwError(
                        "BAD_REQUEST：ellipse 需要 major_radius+minor_radius，"
                        "或 major_point+minor_point"
                    )
                a_mm, b_mm = float(a_val), float(b_val)
                if a_mm <= 0 or b_mm <= 0:
                    raise SwError("BAD_REQUEST：椭圆长/短半轴必须大于 0")
                theta = math.radians(float(raw.get("rotation_deg", 0.0) or 0.0))
                ca, sa = math.cos(theta), math.sin(theta)
                ax, ay = a_mm * ca, a_mm * sa
                bx, by = -b_mm * sa, b_mm * ca
            if abs(ax) + abs(ay) <= 1e-9 or abs(bx) + abs(by) <= 1e-9:
                raise SwError("BAD_REQUEST：椭圆长轴/短轴点与圆心重合，半轴为 0")
            if abs(ax * by - ay * bx) <= 1e-9:
                raise SwError("BAD_REQUEST：椭圆长轴与短轴点共线，无法确定椭圆")
            cx, cy, cz = cx_mm * MM, cy_mm * MM, cz_mm * MM
            seg = sm.CreateEllipse(
                cx, cy, cz,
                cx + ax * MM, cy + ay * MM, cz,
                cx + bx * MM, cy + by * MM, cz,
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "polyline":
            points = raw.get("points") or []
            if len(points) < 2:
                raise SwError("BAD_REQUEST：polyline 至少要两个点")
            pts = [_point(p) for p in points]
            if raw.get("closed", True):
                pts.append(pts[0])
            for i in range(len(pts) - 1):
                seg = sm.CreateLine(*pts[i], *pts[i + 1])
                if seg is not None:
                    segs.append(seg)
        elif kind == "spline":
            # ① 过点样条：ISketchManager.CreateSpline2(PointData, SimulateNaturalEnds)
            # 2026-12-13 实测（波纹管）：101 点一条，出单一面，旋转后是无接缝母线；
            # 端点与其他段坐标完全相同时 SW 自动推断重合，可直接构成闭合轮廓。
            points = raw.get("points") or []
            if len(points) < 2:
                raise SwError("BAD_REQUEST：spline 至少要两个点")
            pts = [_point(p) for p in points]
            flat: list[float] = []
            for p in pts:
                flat.extend(p)
            arr = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(flat))
            # 一参的 CreateSpline 在 pywin32 动态派发下抛
            # `TypeError: 'NoneType' object is not callable`（可选参没被编组），
            # CreateSpline2 才回正常的 SketchSegment。2026-12-13 实测。
            # 第二参是 SimulateNaturalEnds（自然端条件），不是"闭合"。
            seg = sm.CreateSpline2(arr, bool(raw.get("simulate_natural_ends", False)))
            if seg is not None:
                segs.append(seg)
        elif kind == "spline_eq":
            # ② 方程式驱动（显式）：CreateEquationSpline(YExpression, RangeStart, RangeEnd,
            #    IsAngleRange, RotationAngle, XOffset, YOffset, LockStart, LockEnd)
            # 表达式与范围都用模型单位（本机 mm），变量名固定 x。
            yexpr = str(raw.get("y") or raw.get("expr") or "").strip()
            if not yexpr:
                raise SwError("BAD_REQUEST：spline_eq 需要 y 表达式（变量名 x）")
            seg = sm.CreateEquationSpline(
                yexpr,
                float(raw.get("x0", 0.0)),
                float(raw.get("x1", 10.0)),
                bool(raw.get("is_angle", False)),
                float(raw.get("rotation_deg", 0.0) or 0.0),
                float(raw.get("x_offset", 0.0) or 0.0),
                float(raw.get("y_offset", 0.0) or 0.0),
                bool(raw.get("lock_start", False)),
                bool(raw.get("lock_end", False)),
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "spline_eq3":
            # ③ 方程式驱动（参数式）：CreateEquationSpline2(XExpr, YExpr, ZExpr,
            #    RangeStart, RangeEnd, IsAngleRange, RotationAngle, XOffset, YOffset,
            #    LockStart, LockEnd)。变量名统一 t，三段表达式都可引用 t。
            xexpr = str(raw.get("x") or "t").strip()
            yexpr = str(raw.get("y") or "0").strip()
            zexpr = str(raw.get("z") or "0").strip()
            seg = sm.CreateEquationSpline2(
                xexpr, yexpr, zexpr,
                str(raw.get("t0", 0.0)),
                str(raw.get("t1", 6.283185307179586)),
                bool(raw.get("is_angle", False)),
                float(raw.get("rotation_deg", 0.0) or 0.0),
                float(raw.get("x_offset", 0.0) or 0.0),
                float(raw.get("y_offset", 0.0) or 0.0),
                bool(raw.get("lock_start", False)),
                bool(raw.get("lock_end", False)),
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "spline3":
            # ④ 3D / 贴面样条：CreateSpline3(PointData, Surfs, Direction,
            #    SimulateNaturalEnds, Status[BYREF|VARIANT])
            # 坑：Status 必须是 VARIANT(VT_BYREF|VT_VARIANT, VARIANT(VT_I4, 0))，
            # 传 BYREF|I4 / 裸 int / None 全部报「类型不匹配（参数 5）」。
            points = raw.get("points") or []
            if len(points) < 2:
                raise SwError("BAD_REQUEST：spline3 至少要两个点")
            pts = [_point(p) for p in points]
            flat: list[float] = []
            for p in pts:
                flat.extend(p)
            surfs = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT, ())
            direction = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT, ())
            if raw.get("direction"):
                d = [float(v) for v in raw["direction"]][:3]
                direction = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(d))
            status = VARIANT(
                pythoncom.VT_BYREF | pythoncom.VT_VARIANT,
                VARIANT(pythoncom.VT_I4, 0),
            )
            seg = sm.CreateSpline3(
                VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(flat)),
                surfs, direction, bool(raw.get("simulate_natural_ends", False)), status,
            )
            if seg is not None:
                segs.append(seg)
        elif kind == "point":
            # 异型孔靠草图点定位（不是圆），所以这里必须支持单独的点
            p = raw.get("point") or raw.get("from") or raw.get("center")
            seg = sm.CreatePoint(*_point(p))
            if seg is not None:
                segs.append(seg)
        else:
            raise SwError(
                f"BAD_REQUEST：不支持的实体类型 {kind!r}"
                "（可用 line/centerline/rectangle/circle/arc/ellipse/spline/spline_eq/spline_eq3/spline3/polyline/point）"
            )
        # 任意草图实体（含圆弧）可显式设 construction:true 转为构造几何；
        # 不能只靠 centerline 类型，因为 CreateCenterLine 只支持直线。
        if raw.get("construction"):
            if kind == "point":
                raise SwError("BAD_REQUEST：point 不支持 construction")
            for seg in segs:
                try:
                    seg.ConstructionGeometry = True
                except Exception as exc:  # noqa: BLE001
                    raise SwError(
                        f"SKETCH_CONSTRUCTION_FAILED：{kind} 设为构造几何失败（"
                        f"{type(exc).__name__}: {exc}）") from exc
        counts[kind] = counts.get(kind, 0) + 1
        entity_segments.append(segs)
    return counts, entity_segments


def _draw_entities(sm, entities: list[dict[str, Any]]):
    """画草图实体（统一关掉 SW 草图推理）。

    2026-12-15 实测（弹簧垫圈端切）：坐标本来是精确给的，但 SW 的推理会把新端点
    吸到已有实体的边/顶点上 —— top 面上远处的 (40,0)→(50,0) 量出来是 10.000，
    而贴着扫掠体的 (12,0)→(22,0) 被改画成 9.337；于是端切轮廓一贴上去就变形，
    FeatureCut4 四种组合全返回 None（COM_NULL，读作"草图没有封闭轮廓"）。
    AddToDB=True 关掉推理后端点不再动（跟 arc 的修法同源，见 CreateArc 那段注释）。
    """
    prev = None
    try:
        prev = sm.AddToDB
        sm.AddToDB = True
    except Exception:  # noqa: BLE001
        prev = None
    try:
        return _draw_entities_raw(sm, entities)
    finally:
        if prev is not None:
            try:
                sm.AddToDB = prev
            except Exception:  # noqa: BLE001
                pass


# 草图几何关系：用户友好名 -> SW 约束字符串。
# 真机验证（SW2024 SP0.1，2026-12-12，临时件不保存）：
#   horizontal=4 / tangent=6 / concentric=10 / collinear=27；
#   选择必须是段对象 Select2(append,0)，且 SelectionCount 符合预期。
# 注意官方拼写是 sgCOLINEAR（一个 L），写成 sgCOLLINEAR 会被静默忽略。
# 端点重合（coincident）在端点坐标完全相同时由 SW 自动推断，无需显式加；
# 近重合端点的点级选择（SKETCHPOINT）暂未封装，需要时再补。
CONSTRAINT_TOKENS: dict[str, str] = {
    "tangent": "sgTANGENT",
    "concentric": "sgCONCENTRIC",
    "coincident": "sgCOINCIDENT",
    "collinear": "sgCOLINEAR",
    "horizontal": "sgHORIZONTAL",
    "vertical": "sgVERTICAL",
    "parallel": "sgPARALLEL",
    "perpendicular": "sgPERPENDICULAR",
    "equal": "sgSAMELENGTH",
    "symmetric": "sgSYMMETRIC",
    "midpoint": "sgATMIDDLE",
    "fix": "sgFIXED",
}
# 只作用于单个段的约束（不需要 b）。
_SINGLE_SEGMENT_CONSTRAINTS = {"horizontal", "vertical", "fix"}

# ---- 只读回读用的枚举映射（swconst.tlb 实机核对，2026-12-24）----
# 关系类型码 -> 用户友好名；与上面 CONSTRAINT_TOKENS 的键保持一致（14=equal）。
SKETCH_RELATION_TYPE_NAMES: dict[int, str] = {
    0: "invalid", 1: "distance", 2: "angle", 3: "radius", 4: "horizontal",
    5: "vertical", 6: "tangent", 7: "parallel", 8: "perpendicular",
    9: "coincident", 10: "concentric", 11: "symmetric", 12: "midpoint",
    13: "atIntersect", 14: "equal", 15: "diameter", 16: "offsetEdge",
    17: "fixed", 18: "arcAngle90", 19: "arcAngle180", 20: "arcAngle270",
    21: "arcAngleTop", 22: "arcAngleBottom", 23: "arcAngleLeft",
    24: "arcAngleRight", 25: "horizontalPoints", 26: "verticalPoints",
    27: "collinear", 28: "coradial", 29: "snapGrid", 30: "snapLength",
    31: "snapAngle", 32: "useEdge", 33: "ellipseAngle90",
    34: "ellipseAngle180", 35: "ellipseAngle270", 36: "ellipseAngleTop",
    37: "ellipseAngleBottom", 38: "ellipseAngleLeft", 39: "ellipseAngleRight",
    40: "pierce", 41: "doubleDistance", 42: "mergePoints", 43: "angle3Point",
    44: "arcLength", 45: "normal", 46: "normalPoints", 47: "sketchOffset",
    48: "alongX", 49: "alongY", 50: "alongZ", 51: "alongXPoints",
    52: "alongYPoints", 53: "alongZPoints", 54: "parallelYZ", 55: "parallelZX",
    56: "intersection", 57: "patterned", 58: "isobypoint", 59: "sameIsoparam",
    60: "fitSpline", 61: "equalCurvature", 62: "equalTangent", 63: "tangentFace",
    64: "alongX3D", 65: "alongY3D", 66: "alongXPoints3D", 67: "alongYPoints3D",
    68: "traction", 69: "beltTraction", 70: "blockFixedLock",
    71: "blockNormalLock", 72: "blockRotateLock", 73: "fakeSlotConstraint",
    74: "fixedSlot", 75: "sameSlots", 76: "linearPatternCount",
    77: "circularPatternCount", 78: "radialOffset", 79: "planarOffset",
    80: "equalCurv3DAlign", 81: "flangeFaceDist", 82: "conicRho", 83: "c3Touch",
    84: "doubleAngle", 85: "sameCurveLength",
}

# swConstrainedStatus_e
SKETCH_CONSTRAINED_STATUS_NAMES: dict[int, str] = {
    1: "unknown", 2: "underConstrained", 3: "fullyConstrained",
    4: "overConstrained", 5: "noSolution", 6: "invalidSolution",
    7: "autosolveOff",
}
SKETCH_CONSTRAINED_STATUS_LABELS: dict[int, str] = {
    1: "未知", 2: "欠定义", 3: "完全定义", 4: "过定义",
    5: "无解", 6: "无效解", 7: "自动求解关闭",
}

# swDimensionType_e（DisplayDimension.GetType 返回值）
SKETCH_DIMENSION_TYPE_NAMES: dict[int, str] = {
    0: "unknown", 1: "ordinate", 2: "linear", 3: "angular", 4: "arcLength",
    5: "radial", 6: "diameter", 7: "horizontalOrdinate", 8: "verticalOrdinate",
    9: "zAxis", 10: "chamfer", 11: "horizontalLinear", 12: "verticalLinear",
    13: "scalar", 14: "radialLinear", 15: "diametricLinear", 16: "angularOrdinate",
}

# swArcEndCondition_e
SKETCH_ARC_END_CONDITIONS: dict[int, str] = {
    0: "none", 1: "center", 2: "min", 3: "max",
}

# swSketchRelationEntityTypes_e
SKETCH_RELATION_ENTITY_TYPE_NAMES: dict[int, str] = {
    0: "unknown", 1: "subSketch", 2: "point", 3: "line", 4: "arc",
    5: "ellipse", 6: "parabola", 7: "spline", 8: "hatch", 9: "text",
    10: "plane", 11: "cylinder", 12: "sphere", 13: "surface", 14: "dimension",
}

# swDimensionDrivenState_e
DIMENSION_DRIVEN_STATE_NAMES: dict[int, str] = {
    0: "unknown", 1: "driven", 2: "driving",
}


def _resolve_constraint_segment(entity_segments, ref, what: str):
    """把约束里的 a/b 引用解析成一个草图段 COM 对象。

    ref 支持：
      整数 i                -> 第 i 个逻辑实体的第 0 段；
      {"index": i, "seg": j} -> 第 i 个逻辑实体的第 j 段（rectangle/polyline）。
    """
    if isinstance(ref, dict):
        idx = int(ref.get("index", -1))
        sub = int(ref.get("seg", 0))
    else:
        idx, sub = int(ref), 0
    if idx < 0 or idx >= len(entity_segments):
        raise SwError(f"BAD_REQUEST：约束 {what} 引用了不存在的实体下标 {idx}")
    segs = entity_segments[idx]
    if not segs:
        raise SwError(f"BAD_REQUEST：约束 {what} 的实体 {idx} 没有可选段（point 不支持段级约束）")
    if sub < 0 or sub >= len(segs):
        raise SwError(
            f"BAD_REQUEST：约束 {what} 的实体 {idx} 只有 {len(segs)} 段，"
            f"seg={sub} 越界"
        )
    return segs[sub]


def _sketch_object_name(obj, fallback: str = "") -> str:
    """草图/草图特征对象名（GetName/Name 逐级试）；取不到回 fallback。"""
    if obj is None:
        return fallback
    for attr in ("GetName", "Name"):
        try:
            v = _value(obj, attr)
            if v:
                return str(v)
        except Exception:  # noqa: BLE001
            continue
    return fallback


def _sketch_point_xyz_mm(pt) -> list[float]:
    """SketchPoint / 点对象 -> 草图局部 [x,y,z] mm（API 坐标是米）。"""
    if isinstance(pt, (tuple, list)):
        vals = [float(v) for v in pt[:3]]
    else:
        vals = []
        for attr in ("X", "Y", "Z"):
            try:
                vals.append(float(_value(pt, attr)))
            except Exception:  # noqa: BLE001
                vals.append(0.0)
    while len(vals) < 3:
        vals.append(0.0)
    return [round(vals[0] * 1000.0, 6), round(vals[1] * 1000.0, 6), round(vals[2] * 1000.0, 6)]


def _sketch_points(sk) -> list[Any]:
    try:
        return list(_value(sk, "GetSketchPoints2") or [])
    except Exception:  # noqa: BLE001
        try:
            return list(_value(sk, "GetSketchPoints") or [])
        except Exception:  # noqa: BLE001
            return []


def _find_sketch_point_near(sk, coord_mm, tol_mm: float, what: str):
    """在 ActiveSketch 的点里找离 coord_mm 最近的一个，超出容差报 BAD_REQUEST。"""
    pts = _sketch_points(sk)
    if not pts:
        raise SwError(f"BAD_REQUEST：{what} 按坐标找点时当前草图没有点")
    want = [float(v) for v in coord_mm]
    while len(want) < 3:
        want.append(0.0)
    cands = []
    nearest = None
    for idx, pt in enumerate(pts):
        xyz = _sketch_point_xyz_mm(pt)
        d = math.sqrt((xyz[0] - want[0]) ** 2 + (xyz[1] - want[1]) ** 2
                      + (xyz[2] - want[2]) ** 2)
        if nearest is None or d < nearest[0]:
            nearest = (d, idx, pt, xyz)
        if d <= tol_mm:
            cands.append((d, idx, pt, xyz))
    if not cands:
        d, idx, _pt, xyz = nearest
        raise SwError(
            f"BAD_REQUEST：{what} 在坐标 {want[:3]} mm 附近 {tol_mm} mm 内找不到草图点"
            f"（最近点 #{idx} {xyz[:2]}，距离 {round(d, 4)} mm）"
        )
    cands.sort(key=lambda t: (t[0], t[1]))
    d, idx, pt, xyz = cands[0]
    return pt, {
        "kind": "point",
        "via": "coordinate",
        "pointIndex": idx,
        "pointMm": xyz[:2],
        "distanceMm": round(d, 6),
        "matchedCount": len(cands),
    }


def _point_from_segment_feature(sk, seg, field: str, what: str):
    """取段端点/圆心对应的 SketchPoint（优先 GetXxxPoint2，退到 tuple 坐标匹配）。"""
    methods = {
        "center": ("GetCenterPoint2", "GetCenterPoint"),
        "start": ("GetStartPoint2", "GetStartPoint"),
        "end": ("GetEndPoint2", "GetEndPoint"),
    }[field]
    val = None
    via = methods[0]
    for meth in methods:
        try:
            val = _value(seg, meth)
            if val is not None:
                via = meth
                break
        except Exception:  # noqa: BLE001
            continue
    if val is None:
        raise SwError(f"BAD_REQUEST：{what} 取不到段的 {field} 点")
    if isinstance(val, (tuple, list)):
        # 普通端点返回 tuple（米）；换回 SketchPoint 对象以便 Select2。
        pt, info = _find_sketch_point_near(sk, _sketch_point_xyz_mm(val), 0.05, what)
        info["via"] = f"{via}->coordinate"
        return pt, info
    xyz = _sketch_point_xyz_mm(val)
    idx = None
    try:
        for i, p in enumerate(_sketch_points(sk)):
            q = _sketch_point_xyz_mm(p)
            if (abs(q[0] - xyz[0]) < 1e-3 and abs(q[1] - xyz[1]) < 1e-3
                    and abs(q[2] - xyz[2]) < 1e-3):
                idx = i
                break
    except Exception:  # noqa: BLE001
        pass
    info = {"kind": "point", "via": via, "pointMm": xyz[:2]}
    if idx is not None:
        info["pointIndex"] = idx
    return val, info


def _resolve_constraint_target(sk, entity_segments, ref, what: str):
    """把约束 a/b 解析成 (COM对象, kind, 说明)。

    支持：
      整数 / {"index":i,"seg":j}   -> 草图段（原行为）
      {"point": i}                 -> 第 i 个 SketchPoint（0 起，GetSketchPoints2 顺序）
      {"point": [x,y]| [x,y,z]}    -> 草图局部坐标最近的 SketchPoint（默认容差 0.05 mm；
                                      可加 tolerance_mm/tol）
      {"center_of": 实体引用}      -> 该圆/圆弧的圆心点（也认 arc_center）
      {"endpoint_of": 实体引用, "which":"start"|"end"} -> 该段起点/终点
      {"sketch_point": ...}        -> point 的别名
    """
    if not isinstance(ref, dict):
        seg = _resolve_constraint_segment(entity_segments, ref, what)
        return seg, "segment", {"kind": "segment", "via": "entity", "entity": ref}

    if "point" in ref or "sketch_point" in ref:
        spec = ref.get("point", ref.get("sketch_point"))
        if isinstance(spec, dict):
            # 允许 {"point": {"center_of": 0}} / {"point": {"endpoint_of":0,...}}
            inner = dict(spec)
            if "tolerance_mm" in ref and "tolerance_mm" not in inner:
                inner["tolerance_mm"] = ref["tolerance_mm"]
            if "tol" in ref and "tol" not in inner:
                inner["tol"] = ref["tol"]
            return _resolve_constraint_target(sk, entity_segments, inner, what)
        if isinstance(spec, (list, tuple)):
            tol_raw = ref.get("tolerance_mm", ref.get("tol", 0.05))
            try:
                tol = float(tol_raw)
            except (TypeError, ValueError):
                raise SwError(f"BAD_REQUEST：{what}.tolerance_mm 必须是数字")
            if tol < 0:
                raise SwError(f"BAD_REQUEST：{what}.tolerance_mm 不能为负")
            pt, info = _find_sketch_point_near(sk, spec, tol, what)
            return pt, "point", info
        if isinstance(spec, bool):
            raise SwError(f"BAD_REQUEST：{what}.point 不支持布尔值")
        try:
            idx = int(spec)
        except (TypeError, ValueError):
            raise SwError(
                f"BAD_REQUEST：{what}.point 只认点索引、[x,y] 坐标，或 center_of/endpoint_of 对象")
        pts = _sketch_points(sk)
        if idx < 0 or idx >= len(pts):
            raise SwError(
                f"BAD_REQUEST：{what}.point={idx} 越界（当前草图共 {len(pts)} 个点，0 起）")
        xyz = _sketch_point_xyz_mm(pts[idx])
        return pts[idx], "point", {
            "kind": "point", "via": "index", "pointIndex": idx, "pointMm": xyz[:2]}

    if "center_of" in ref or "arc_center" in ref:
        inner = ref.get("center_of", ref.get("arc_center"))
        seg = _resolve_constraint_segment(entity_segments, inner, f"{what}.center_of")
        pt, info = _point_from_segment_feature(sk, seg, "center", f"{what}.center_of")
        return pt, "point", info

    if "endpoint_of" in ref:
        inner = ref.get("endpoint_of")
        which = str(ref.get("which") or "start").strip().lower()
        if which in ("first", "from", "p1"):
            which = "start"
        if which in ("last", "to", "p2"):
            which = "end"
        if which not in ("start", "end"):
            raise SwError(f"BAD_REQUEST：{what}.which 只认 start/end")
        seg = _resolve_constraint_segment(entity_segments, inner, f"{what}.endpoint_of")
        pt, info = _point_from_segment_feature(sk, seg, which, f"{what}.endpoint_of")
        info["endpoint"] = which
        return pt, "point", info

    if "index" in ref or "seg" in ref:
        seg = _resolve_constraint_segment(entity_segments, ref, what)
        return seg, "segment", {"kind": "segment", "via": "entity", "entity": ref}

    raise SwError(
        f"BAD_REQUEST：{what} 引用格式不支持；可用实体下标/{{index,seg}}，"
        '或 {"point":i}/{"point":[x,y]}/{"center_of":i}/{"endpoint_of":i,"which":"start"}')


def _ensure_sketch_editing(doc, sm=None, sketch_name: str = "", what: str = "",
                           allow_reenter: bool = True):
    """确保当前在草图编辑态；丢失时尝试重进已知草图，失败则显式报错。

    背景：部分命令（如 EditRebuild3）会退出草图编辑态；后续 Select/SketchAddConstraints/
    尺寸创建在非编辑态下可能静默无效。这里绝不假装成功：能自动重进就重进并回报 recovered，
    否则抛 SKETCH_NOT_ACTIVE。
    """
    sm = sm or _value(doc, "SketchManager")
    sk = None
    try:
        sk = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        sk = None
    info = {
        "what": what,
        "activeBefore": sk is not None,
        "recovered": False,
        "sketch": _sketch_object_name(sk, sketch_name),
    }
    if sk is not None:
        return sk, info
    if not allow_reenter:
        raise SwError(
            "SKETCH_NOT_ACTIVE：%s 需要草图编辑态，但 ActiveSketch 为空" % (what or "当前操作"))
    # 先试最后添加的特征（新建草图场景最快，不扫特征树）
    feat = None
    via = ""
    try:
        last = _value(doc.Extension, "GetLastFeatureAdded")
    except Exception:  # noqa: BLE001
        last = None
    if last is not None:
        try:
            lname = str(_value(last, "Name"))
            ltype = str(_value(last, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            lname, ltype = "", ""
        is_sketch = ltype == "ProfileFeature" or "Sketch" in ltype or "Profile" in ltype
        if is_sketch and (not sketch_name or lname == sketch_name or sketch_name in lname):
            feat, via = last, "lastFeature"
            sketch_name = lname or sketch_name
    if feat is None and sketch_name:
        try:
            _clear_selection(doc)
            ok = bool(_value(doc, "SelectByID2", sketch_name, "SKETCH",
                             0.0, 0.0, 0.0, False, 0, None, 0))
            if ok:
                # SelectByID2 之后无需再取 Feature 对象，EditSketch 直接进选中草图
                via = "selectByName"
            else:
                for n, kind, f in tree_items(doc):
                    if n == sketch_name or (kind == "ProfileFeature" and sketch_name in n):
                        feat, via = f, "tree"
                        break
        except Exception:  # noqa: BLE001
            feat = None
    if via == "selectByName":
        try:
            _value(doc, "EditSketch")
        except Exception as exc:  # noqa: BLE001
            raise SwError(
                f"SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，"
                f"重新进入草图 {sketch_name!r} 失败（{type(exc).__name__}: {exc}）"
                % (what or "当前操作")) from exc
    elif feat is not None:
        try:
            _clear_selection(doc)
            try:
                picked = bool(feat.Select4(False, empty_dispatch()))
            except Exception:  # noqa: BLE001
                picked = bool(feat.Select2(False, 0))
            if not picked:
                raise SwError("选不中草图特征")
            _value(doc, "EditSketch")
        except Exception as exc:  # noqa: BLE001
            raise SwError(
                f"SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，"
                f"重新进入草图 {sketch_name!r} 失败（{type(exc).__name__}: {exc}）"
                % (what or "当前操作")) from exc
    else:
        raise SwError(
            "SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，且%s找不到可重新进入的草图；"
            "请勿在退出草图后继续加约束/尺寸"
            % (what or "当前操作",
               f"草图 {sketch_name!r}" if sketch_name else "未指定草图名"))
    try:
        sk = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        sk = None
    if sk is None:
        raise SwError(
            "SKETCH_NOT_ACTIVE：%s 时 ActiveSketch 为空，尝试重新进入%s后仍为空"
            % (what or "当前操作", f"草图 {sketch_name!r}" if sketch_name else "草图"))
    info.update({"recovered": True, "sketch": _sketch_object_name(sk, sketch_name),
                 "via": via})
    try:
        sys.stderr.write("sw_forge sketch: %s 草图编辑态丢失，已重新进入 %s（%s）\n" %
                         (what or "sketch", info["sketch"], via))
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    return sk, info


def _select_sketch_segment(seg, append: bool) -> bool:
    """选中一个草图段；Select2 优先，失败退 Select4（空 callout dispatch）。"""
    try:
        if bool(seg.Select2(append, 0)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(seg.Select4(append, VARIANT(pythoncom.VT_DISPATCH, None)))
    except Exception:  # noqa: BLE001
        return False


def _sketch_relation_types(sk) -> list[int]:
    """回读当前草图全部几何关系的类型号（GetRelationType 是属性，不是方法）。"""
    try:
        rm = sk.RelationManager
        rels = list(rm.GetRelations(0) or [])
    except Exception:  # noqa: BLE001
        return []
    types: list[int] = []
    for r in rels:
        try:
            v = getattr(r, "GetRelationType", None)
            types.append(int(v() if callable(v) else v))
        except Exception:  # noqa: BLE001
            continue
    return types


def _apply_sketch_constraints(doc, sm, entity_segments, constraints,
                              sketch_name: str | None = None) -> dict[str, Any]:
    """在草图编辑态内逐条加几何关系。

    a/b 既可以是原实体引用（整数 / {"index":i,"seg":j}），也可以是点级引用：
      {"point": i} / {"point": [x,y]} / {"center_of": 实体引用} /
      {"endpoint_of": 实体引用, "which": "start"|"end"}。
    SW 的 SketchAddConstraints 无返回值、对"已满足/非法名"不抛异常，所以：
      - 调用前校验约束名与引用（非法直接 BAD_REQUEST，不进 SW）；
      - 每条记录 selected / 目标说明 / 关系类型增量 / 错误；
      - 不因为单条约束失败而中断整张草图（几何仍可拉伸），但失败必须在回包里可见；
      - 若 ActiveSketch 丢失（例如中途触发重建退出草图），自动尝试重进已知草图，
        重进失败则显式抛 SKETCH_NOT_ACTIVE，绝不假装成功。
    """
    if not constraints:
        return {"requested": 0, "applied": 0, "failed": 0, "items": [],
                "relationCount": None, "constrainedStatus": None, "editState": None}
    if not isinstance(constraints, list):
        raise SwError("BAD_REQUEST：constraints 必须是数组")
    sk, edit_state = _ensure_sketch_editing(
        doc, sm, sketch_name or "", "constraints", allow_reenter=True)

    # 先把全部约束解析/校验完，避免一半合法一半参数错的尴尬。
    parsed: list[dict[str, Any]] = []
    for i, c in enumerate(constraints):
        if not isinstance(c, dict):
            raise SwError(f"BAD_REQUEST：constraints[{i}] 必须是对象")
        ctype = str(c.get("type", "")).strip().lower()
        token = CONSTRAINT_TOKENS.get(ctype)
        if token is None:
            raise SwError(
                f"BAD_REQUEST：不支持的约束类型 {ctype!r}；"
                f"可用 {sorted(CONSTRAINT_TOKENS)}"
            )
        obj_a, kind_a, info_a = _resolve_constraint_target(
            sk, entity_segments, c.get("a"), f"constraints[{i}].a")
        obj_b = kind_b = info_b = None
        if ctype not in _SINGLE_SEGMENT_CONSTRAINTS:
            if c.get("b") is None:
                raise SwError(f"BAD_REQUEST：{ctype} 约束需要 b（第二个实体或点）")
            obj_b, kind_b, info_b = _resolve_constraint_target(
                sk, entity_segments, c.get("b"), f"constraints[{i}].b")
        parsed.append({"i": i, "type": ctype, "token": token,
                       "obj_a": obj_a, "kind_a": kind_a, "info_a": info_a,
                       "obj_b": obj_b, "kind_b": kind_b, "info_b": info_b})

    before_types = _sketch_relation_types(sk)
    items: list[dict[str, Any]] = []
    applied = 0
    failed = 0
    for p in parsed:
        i = p["i"]
        ctype = p["type"]
        token = p["token"]
        # 每条之前确认仍在草图编辑态；丢了就试重进，重不进直接报错（不静默算成功）
        try:
            sk, cur_state = _ensure_sketch_editing(
                doc, sm, edit_state.get("sketch") or sketch_name or "",
                f"constraints[{i}]", allow_reenter=True)
        except SwError as exc:
            raise SwError(
                f"SKETCH_EDIT_STATE_LOST：加第 {i} 条 {ctype} 约束前 ActiveSketch 丢失，"
                f"自动重进失败（{exc}）") from exc
        if cur_state.get("recovered"):
            edit_state["recovered"] = True
            edit_state.setdefault("recoveredAt", []).append(i)
            # 换进重进后的草图对象：关系基线以当前为准，避免误报新增
            before_types = _sketch_relation_types(sk)
        doc.ClearSelection2(True)
        ok_a = _select_sketch_segment(p["obj_a"], False)
        ok_b = True
        if p["obj_b"] is not None:
            ok_b = _select_sketch_segment(p["obj_b"], True)
        if not (ok_a and ok_b):
            failed += 1
            items.append({"index": i, "type": ctype, "token": token,
                          "status": "select_failed", "selected": [ok_a, ok_b],
                          "targets": [p["info_a"], p["info_b"]]})
            continue
        try:
            doc.SketchAddConstraints(token)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            items.append({"index": i, "type": ctype, "token": token,
                          "status": "error", "error": f"{type(exc).__name__}: {exc}",
                          "targets": [p["info_a"], p["info_b"]]})
            continue
        # SW 对"本就满足"的约束不新增关系，这不算失败；只记录是否有新增类型。
        after_types = _sketch_relation_types(sk)
        new_types = [t for t in after_types if t not in before_types]
        before_types = after_types
        applied += 1
        items.append({"index": i, "type": ctype, "token": token,
                      "status": "accepted", "newRelationTypes": new_types,
                      "selected": [ok_a, ok_b], "targetKinds": [p["kind_a"], p["kind_b"]],
                      "targets": [p["info_a"], p["info_b"]]})
    relation_count = len(before_types)
    constrained_status = None
    if sk is not None:
        try:
            raw = _value(sk, "GetConstrainedStatus")
            constrained_status = int(raw) if raw is not None else None
        except Exception:  # noqa: BLE001
            constrained_status = None
    return {"requested": len(constraints), "applied": applied, "failed": failed,
            "items": items, "relationCount": relation_count,
            "constrainedStatus": constrained_status, "editState": edit_state}


# ---------------------------------------------------------------------------
# 草图驱动尺寸（dimension）——2026-12-12 真机消融结论（临时件零件60/61）：
#   * 直接 AddRadialDimension2 / AddHorizontalDimension2 / AddDimension2 会弹
#     模态「修改」尺寸值框（#32770 标题“修改”），COM 调用阻塞到人工确认，
#     表现为“死锁”。根因是用户偏好 swInputDimValOnCreate(=10) 默认开。
#   * 建尺寸前 SetUserPreferenceToggle(10, False) 后，三个方法均 0.05~0.09s
#     返回 DisplayDimension；SetSystemValue3(米/弧度, 1, None) rc=0 可驱动，
#     退出草图 EditRebuild3 后回读一致（半径10→12、水平距20→25、角度45°）。
#   * 角度 SystemValue 是弧度；线性/半径是米。
# 与几何约束（constraints）的区别：约束只定关系，尺寸定数值；两者可叠加，
# 但同一自由度不要既 fix 又给驱动尺寸（会过定义）。
# ---------------------------------------------------------------------------

# kind -> (COM 方法, 是否需要第二个实体, 值单位)
DIMENSION_KINDS: dict[str, tuple[str, bool, str]] = {
    "radius": ("AddRadialDimension2", False, "mm"),
    "diameter": ("AddDiameterDimension2", False, "mm"),
    "length": ("AddDimension2", False, "mm"),
    "horizontal": ("AddHorizontalDimension2", True, "mm"),
    "vertical": ("AddVerticalDimension2", True, "mm"),
    "distance": ("AddDimension2", True, "mm"),
    "angle": ("AddDimension2", True, "deg"),
}
_DIM_INPUT_TOGGLE = 10  # swUserPreferenceToggle_e.swInputDimValOnCreate

# 草图尺寸「弧端条件」：SetArcEndCondition(Index, Condition) 的入参映射。
# 实机（钩形草图 240 尺寸）验证：Index=1 条件 Min -> GetArcEndCondition 回读 [2, 0]。
_ARC_END_INDEX: dict[str, int] = {
    "1": 1, "first": 1, "start": 1, "起点": 1,
    "2": 2, "second": 2, "end": 2, "终点": 2,
}
_ARC_END_CONDITION_CODES: dict[str, int] = {
    "none": 0, "0": 0, "无": 0,
    "center": 1, "1": 1, "圆心": 1,
    "min": 2, "2": 2, "最小": 2,
    "max": 3, "3": 3, "最大": 3,
}


def _parse_arc_end_condition(raw, where: str) -> dict[str, Any] | None:
    """解析 dimensions[i].arc_end_condition。

    规范写法：{"index": 1, "condition": "min"}（index 1=起点端/2=终点端；
    condition 取 none/center/min/max 或 0..3）。也认 {start:...}/{end:...} 单端写法。
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        raw = {"index": raw[0], "condition": raw[1]}
    if not isinstance(raw, dict):
        raise SwError(
            f"BAD_REQUEST：{where} 要是对象，如 {{\"index\":1,\"condition\":\"min\"}}"
        )
    # {start:"min"} / {end:"center"} 单端写法
    if "condition" not in raw and ("start" in raw or "end" in raw):
        keys = [k for k in ("start", "end") if k in raw]
        if len(keys) != 1:
            raise SwError(f"BAD_REQUEST：{where} 不能同时给 start 和 end")
        key = keys[0]
        raw = {"index": key, "condition": raw[key]}
    if "index" not in raw or ("condition" not in raw and "value" not in raw):
        raise SwError(
            f"BAD_REQUEST：{where} 需要 index(1=起点端/2=终点端) 和 condition"
            "（none/center/min/max 或 0..3）"
        )
    idx_raw = str(raw.get("index")).strip().lower()
    try:
        index = _ARC_END_INDEX[idx_raw]
    except KeyError:
        raise SwError(
            f"BAD_REQUEST：{where}.index={raw.get('index')!r} 不合法，只认 1/2 或 start/end"
        )
    cond_raw = raw.get("condition", raw.get("value"))
    if isinstance(cond_raw, bool):
        raise SwError(f"BAD_REQUEST：{where}.condition 不支持布尔值")
    cond_key = str(cond_raw).strip().lower()
    if cond_key not in _ARC_END_CONDITION_CODES:
        raise SwError(
            f"BAD_REQUEST：{where}.condition={cond_raw!r} 不合法，"
            "只认 none/center/min/max 或 0..3"
        )
    code = _ARC_END_CONDITION_CODES[cond_key]
    return {
        "index": index,
        "condition": code,
        "conditionName": SKETCH_ARC_END_CONDITIONS.get(code, str(code)),
    }


def _dim_read_value(dim, unit: str) -> float | None:
    """读尺寸当前值：线性/半径返回 mm，角度返回度。"""
    try:
        v = float(dim.SystemValue)
    except Exception:  # noqa: BLE001
        return None
    if unit == "deg":
        return round(math.degrees(v), 4)
    return round(v / MM, 4)


def _dim_default_text_mm(kind: str, a_pts, b_pts) -> list[float]:
    """没给 text 时按实体包围盒给一个不压图元的标注落点（仅影响显示位置）。"""
    pts = list(a_pts) + list(b_pts or [])
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    if kind == "horizontal":
        return [round(cx, 3), round(min(ys) - 12.0, 3)]
    if kind == "vertical":
        return [round(max(xs) + 12.0, 3), round(cy, 3)]
    if kind in ("radius", "diameter"):
        return [round(cx + 14.0, 3), round(cy + 14.0, 3)]
    if kind == "angle":
        # 找两线共顶点，沿两射线夹角平分线放标注，决定标锐角还是钝角。
        vertex = None
        for p in a_pts:
            for q in b_pts or []:
                if abs(p[0] - q[0]) < 1e-2 and abs(p[1] - q[1]) < 1e-2:
                    vertex = p
                    break
            if vertex:
                break
        if vertex:
            def _other(pts):
                if abs(pts[0][0] - vertex[0]) < 1e-2 and abs(pts[0][1] - vertex[1]) < 1e-2:
                    return pts[1]
                return pts[0]
            d1 = _other(a_pts)
            d2 = _other(b_pts)
            u1 = (d1[0] - vertex[0], d1[1] - vertex[1])
            u2 = (d2[0] - vertex[0], d2[1] - vertex[1])
            n1 = math.hypot(*u1) or 1.0
            n2 = math.hypot(*u2) or 1.0
            bx = u1[0] / n1 + u2[0] / n2
            by = u1[1] / n1 + u2[1] / n2
            bn = math.hypot(bx, by)
            if bn > 1e-6:
                return [round(vertex[0] + bx / bn * 15.0, 3),
                        round(vertex[1] + by / bn * 15.0, 3)]
    return [round(cx + 10.0, 3), round(cy + 10.0, 3)]


def _apply_sketch_dimensions(doc, entity_segments, dimensions,
                             sm=None, sketch_name: str | None = None) -> dict[str, Any]:
    """在草图编辑态内逐条建驱动尺寸并可选改值。

    与约束一致：非法类型/越界下标在碰 SW 前直接 BAD_REQUEST；单条失败不中断
    整张草图，但在 items 里可见。建尺寸期间临时关闭“创建时输入值”模态框，
    结束（含异常）恢复原偏好。ActiveSketch 丢失时先尝试重进已知草图，
    重进失败直接抛 SKETCH_NOT_ACTIVE。
    """
    if not dimensions:
        return {"requested": 0, "created": 0, "failed": 0, "items": [],
                "editState": None}
    if not isinstance(dimensions, list):
        raise SwError("BAD_REQUEST：dimensions 必须是数组")

    parsed: list[dict[str, Any]] = []
    for i, d in enumerate(dimensions):
        if not isinstance(d, dict):
            raise SwError(f"BAD_REQUEST：dimensions[{i}] 必须是对象")
        kind = str(d.get("type", "")).strip().lower()
        if kind not in DIMENSION_KINDS:
            raise SwError(
                f"BAD_REQUEST：不支持的尺寸类型 {kind!r}；"
                f"可用 {sorted(DIMENSION_KINDS)}"
            )
        method, need_b, unit = DIMENSION_KINDS[kind]
        seg_a = _resolve_constraint_segment(entity_segments, d.get("a"),
                                            f"dimensions[{i}].a")
        seg_b = None
        if need_b:
            if d.get("b") is None:
                raise SwError(f"BAD_REQUEST：{kind} 尺寸需要 b（第二个实体）")
            seg_b = _resolve_constraint_segment(entity_segments, d.get("b"),
                                               f"dimensions[{i}].b")
        value = d.get("value", None)
        if value is not None:
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise SwError(f"BAD_REQUEST：dimensions[{i}].value 必须是数字")
        text = d.get("text", None)
        if text is not None:
            if not (isinstance(text, (list, tuple)) and len(text) == 2
                    and all(isinstance(v, (int, float)) for v in text)):
                raise SwError(f"BAD_REQUEST：dimensions[{i}].text 必须是 [x,y]（mm）")
            text = [float(text[0]), float(text[1])]
        aec = _parse_arc_end_condition(
            d.get("arc_end_condition", d.get("arcEndCondition")),
            f"dimensions[{i}].arc_end_condition",
        )
        parsed.append({"i": i, "kind": kind, "method": method, "unit": unit,
                       "seg_a": seg_a, "seg_b": seg_b, "value": value, "text": text,
                       "aec": aec})

    sm = sm or _value(doc, "SketchManager")
    sk, edit_state = _ensure_sketch_editing(
        doc, sm, sketch_name or "", "dimensions", allow_reenter=True)

    # 关“创建尺寸时输入值”模态框。注意偏好开关在 ISldWorks 应用对象上，
    # 不是 IModelDoc2（在 doc 上调会静默失败，2026-12-12 零件62 实测）。
    app = None
    try:
        app = _value(doc, "Application")
    except Exception:  # noqa: BLE001
        app = None
    if app is None:
        try:
            import win32com.client as _w32
            app = _w32.GetActiveObject(PROGID)
        except Exception:  # noqa: BLE001
            app = None
    old_toggle = None
    if app is not None:
        try:
            old_toggle = app.GetUserPreferenceToggle(_DIM_INPUT_TOGGLE)
            app.SetUserPreferenceToggle(_DIM_INPUT_TOGGLE, False)
        except Exception:  # noqa: BLE001
            old_toggle = None

    # 兜底：即便开关没生效，也在标注期间自动确认“修改”模态框，避免 COM 阻塞。
    stop_guard = threading.Event()

    def _modify_guard():
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WM_COMMAND = 0x0111
        IDOK = 1

        def _enum(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            if buf.value == "#32770":
                title = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, title, 256)
                if title.value == "修改":
                    user32.PostMessageW(hwnd, WM_COMMAND, IDOK, 0)
            return True

        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        while not stop_guard.wait(0.2):
            try:
                user32.EnumWindows(proc(_enum), 0)
            except Exception:  # noqa: BLE001
                pass

    guard = threading.Thread(target=_modify_guard, daemon=True)
    guard.start()

    items: list[dict[str, Any]] = []
    created = 0
    failed = 0
    aec_applied = 0
    try:
        for p in parsed:
            i = p["i"]
            kind = p["kind"]
            # 编辑态保护放在 try 外：重进失败必须抛 SKETCH_NOT_ACTIVE，
            # 不能被下面的通用 except 吞成一条普通 failed item。
            sk, cur_state = _ensure_sketch_editing(
                doc, sm, edit_state.get("sketch") or sketch_name or "",
                f"dimensions[{i}]", allow_reenter=True)
            if cur_state.get("recovered"):
                edit_state["recovered"] = True
                edit_state.setdefault("recoveredAt", []).append(i)
            try:
                a_pts = _seg_endpoints_mm(p["seg_a"])
                b_pts = _seg_endpoints_mm(p["seg_b"]) if p["seg_b"] is not None else None
                if p["text"] is not None:
                    tx, ty = p["text"]
                else:
                    tx, ty = _dim_default_text_mm(kind, a_pts, b_pts)

                doc.ClearSelection2(True)
                ok_a = _select_sketch_segment(p["seg_a"], False)
                ok_b = True
                if p["seg_b"] is not None:
                    ok_b = _select_sketch_segment(p["seg_b"], True)
                if not (ok_a and ok_b):
                    failed += 1
                    items.append({"index": i, "type": kind, "status": "select_failed",
                                  "selected": [ok_a, ok_b]})
                    continue

                dd = _value(doc, p["method"], tx * MM, ty * MM, 0.0)
                if dd is None:
                    failed += 1
                    items.append({"index": i, "type": kind, "status": "no_dimension"})
                    continue
                dim = _value(dd, "GetDimension2", 0)
                before = _dim_read_value(dim, p["unit"])
                set_rc = None
                after = before
                if p["value"] is not None and dim is not None:
                    new_value = math.radians(p["value"]) if p["unit"] == "deg" \
                        else p["value"] * MM
                    try:
                        set_rc = int(_value(dim, "SetSystemValue3", new_value, 1, None))
                    except Exception as exc:  # noqa: BLE001
                        set_rc = f"error:{type(exc).__name__}"
                    after = _dim_read_value(dim, p["unit"])
                name = None
                try:
                    name = str(dim.FullName)
                except Exception:  # noqa: BLE001
                    pass
                aec_result = None
                if p["aec"] is not None:
                    want_idx = p["aec"]["index"]
                    want_code = p["aec"]["condition"]
                    aec_result = {
                        "index": want_idx,
                        "requested": p["aec"]["conditionName"],
                        "condition": want_code,
                        "returnCode": None,
                        "readback": None,
                        "readbackNames": None,
                        "ok": False,
                    }
                    if dim is None:
                        aec_result["error"] = "dimension object unavailable"
                    else:
                        try:
                            rc = int(_value(dim, "SetArcEndCondition", want_idx, want_code))
                            aec_result["returnCode"] = rc
                        except Exception as exc:  # noqa: BLE001
                            rc = None
                            aec_result["returnCode"] = f"error:{type(exc).__name__}: {exc}"
                        try:
                            rb = [int(_value(dim, "GetArcEndCondition", 1)),
                                  int(_value(dim, "GetArcEndCondition", 2))]
                            aec_result["readback"] = rb
                            aec_result["readbackNames"] = [
                                SKETCH_ARC_END_CONDITIONS.get(v, str(v)) for v in rb
                            ]
                            aec_result["ok"] = bool(
                                isinstance(rc, int) and rc == 0
                                and rb[want_idx - 1] == want_code
                            )
                        except Exception as exc:  # noqa: BLE001
                            aec_result["readbackError"] = f"{type(exc).__name__}: {exc}"
                            # 回读不了时只能信 SetArcEndCondition 的返回值
                            aec_result["ok"] = bool(isinstance(rc, int) and rc == 0)
                    if aec_result["ok"]:
                        aec_applied += 1
                created += 1
                item = {
                    "index": i, "type": kind, "method": p["method"], "name": name,
                    "status": "created", "unit": p["unit"],
                    "before": before, "requested": p["value"], "after": after,
                    "setValueReturn": set_rc,
                }
                if aec_result is not None:
                    item["arcEndCondition"] = aec_result
                items.append(item)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                items.append({"index": i, "type": kind, "status": "error",
                              "error": f"{type(exc).__name__}: {exc}"})
    finally:
        stop_guard.set()
        if app is not None and old_toggle is not None:
            try:
                app.SetUserPreferenceToggle(_DIM_INPUT_TOGGLE, old_toggle)
            except Exception:  # noqa: BLE001
                pass

    return {"requested": len(parsed), "created": created, "failed": failed,
            "arcEndConditionApplied": aec_applied, "items": items,
            "editState": edit_state}


def ref_plane(doc, on: str = "front", distance_mm: float = 50.0, flip: bool = False) -> dict[str, Any]:
    """在标准基准面上偏移出一个平行新基准面。

    `on` 认 front/top/right 或已存在基准面的名字（`_pick_plane` 同一套）。
    偏移量单位 mm，`flip=true` 取反方向。

    纪律：任何需要"新特征叫什么"的地方都走 `GetLastFeatureAdded`，别再读整棵树。
    `feature_names` 一次 40–300 s（螺旋线或在场实体时更久），会把 COM 调用饿死；
    2026-12-10 已把 ref_plane/sketch/sketch_on_face/extrude/revolve/loft/hole/build
    里的前后差集全部摘掉。
    约束常量 8 = swRefPlaneReferenceConstraint_Distance，距离单位是米。

    约束常量表（2026-12-10 从 `swconst.tlb` 直接 dump 出来的，别再猜）：
      1 Parallel / 2 Perpendicular / 4 Coincident / 8 Distance / 16 Angle
      32 Tangent / 64 Project / 128 MidPlane
      256 Flip / 512 OriginOnCurve / 1024 ProjectToNearest / 2048 ...
    **每多一个引用，SelectByID2 的 mark 必须跟着变 0/1/2**——所以这里单引用
    用 mark 0 就够；两个引用见 `plane_on_curve`。
    """
    _require_part(doc, "基准面")
    plane_name, plane_feat = _pick_plane(doc, on)
    _clear_selection(doc)
    if not select_plane(doc, plane_name, plane_feat):
        raise SwError(f"COM_ERROR：选不中基准面 {plane_name!r}")
    dist = float(distance_mm) * MM
    if flip:
        dist = -dist
    if abs(dist) < 1e-12:
        raise SwError("BAD_REQUEST：偏移距离不能为 0")
    feat = _value(doc.FeatureManager, "InsertRefPlane", 8, dist, 0, 0.0, 0, 0.0)
    if feat is None:
        raise SwError(
            "REF_PLANE_FAILED：SolidWorks 没建出偏移基准面。"
            "检查基准面是否真被选中、距离是否非 0"
        )
    name = str(_value(feat, "Name"))
    kind = ""
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    out = {
        "op": "plane",
        "base": plane_name,
        "name": name,
        "type": kind,
        "distanceMm": float(distance_mm) * (-1 if flip else 1),
        "newFeatures": [name],
    }
    axes = ref_plane_axes(feat)
    if axes:
        out["axes"] = axes
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def ref_plane_axes(feat) -> dict[str, list[float]] | None:
    """读自定义基准面自身的坐标系（`RefPlane.Transform.ArrayData`）。

    2026-12-14 从 `基准面3`（上视绕基准轴1 转 30°）dump 出的真值：
      [0,0,-1,  -0.866,0.5,0,  0.5,0.866,0,  0,0,0,  1,0,0,0]
    前 12 个数是**列主序 3×3**的三列：u、v、n（模型坐标，互相正交），
    实测 u=(0,0,-1)、v=(-0.866,0.5,0)、n=(0.5,0.866,0)——法向就是第三列，
    与"上视绕 Z 转 30° 得到 60° 方向法向"的几何预期一致。
    读不到返回 None，调用方自己决定是否硬失败。
    """
    try:
        obj = feat.GetSpecificFeature2
        mat = obj.Transform
        data = [float(v) for v in mat.ArrayData]
    except Exception:  # noqa: BLE001
        return None
    if len(data) < 12:
        return None
    return {
        "u": [round(data[0], 6), round(data[1], 6), round(data[2], 6)],
        "v": [round(data[3], 6), round(data[4], 6), round(data[5], 6)],
        "n": [round(data[6], 6), round(data[7], 6), round(data[8], 6)],
        "origin_mm": [round(data[9] / MM, 4), round(data[10] / MM, 4), round(data[11] / MM, 4)]
        if len(data) >= 12 else None,
    }


_REF_PLANE_CONSTRAINTS = {
    "parallel": 1,
    "perpendicular": 2,
    "coincident": 4,
    "distance": 8,
    "angle": 16,
    "tangent": 32,
    "project": 64,
    "midplane": 128,
    "mid": 128,
}


def _select_face_at(doc, point_mm, append: bool = False, mark: int = 0) -> bool:
    """按模型坐标点选实体面（`SelectByID2` 的 FACE 通道，可设 mark）。

    `SelectByID2("", "FACE", x, y, z, append, mark, callout, 0)` 三个坐标单位是**米**，
    点取面中心（`_sketch_face_core` 给的 `center_mm`）最稳；点落在面外会选到空。
    """
    try:
        return bool(doc.Extension.SelectByID2(
            "", "FACE",
            float(point_mm[0]) * MM, float(point_mm[1]) * MM, float(point_mm[2]) * MM,
            bool(append), int(mark), empty_dispatch(), 0))
    except Exception:  # noqa: BLE001
        return False


# 2026-12-25：SelectByID2("FACE") 是**按当前视角射线拾取**的——目标面背对镜头时
# 即使点确实在面内也会选不中（feat_dome 在默认等轴测下选 +Y 圆端面实测 SELECT_FAILED，
# ShowNamedView2("*上视") 后同一个点立刻选中）。以下两张表把面法向映射到能看见它的标准视图。
_FACE_VIEW_BY_NORMAL = (
    ((0.0, 1.0, 0.0), "*上视"), ((0.0, -1.0, 0.0), "*下视"),
    ((0.0, 0.0, 1.0), "*前视"), ((0.0, 0.0, -1.0), "*后视"),
    ((1.0, 0.0, 0.0), "*右视"), ((-1.0, 0.0, 0.0), "*左视"),
)
_FACE_VIEW_ORDER = ("*上视", "*前视", "*右视", "*下视", "*后视", "*左视")


def face_view_candidates(normal_mm=None) -> list[str]:
    """能看见法向为 normal_mm 的面的标准视图，最正的排前面；没给法向则按默认顺序。"""
    if not normal_mm:
        return list(_FACE_VIEW_ORDER)
    try:
        n = [float(v) for v in list(normal_mm)[:3]]
    except Exception:  # noqa: BLE001
        return list(_FACE_VIEW_ORDER)
    ln = math.sqrt(sum(v * v for v in n))
    if ln <= 1e-12:
        return list(_FACE_VIEW_ORDER)
    n = [v / ln for v in n]
    scored = []
    for vec, vname in _FACE_VIEW_BY_NORMAL:
        dot = sum(a * b for a, b in zip(n, vec))
        scored.append((-dot, _FACE_VIEW_ORDER.index(vname), vname))
    scored.sort()
    return [vname for _d, _i, vname in scored]


def select_face_with_view_retry(doc, point_mm, normal_mm=None, append: bool = False,
                                mark: int = 1) -> tuple[bool, str | None]:
    """按点选面，背视图失败时自动切到能看见它的标准视图重试。

    返回 (是否选中, 用过的视图名)。第一次就在当前视图选中时视图名为 None（不动视角）。
    成功后不切回原视图（SW 没有便宜可靠的"原名视图"可回读）。
    """
    if _select_face_at(doc, point_mm, append=append, mark=mark):
        return True, None
    for vname in face_view_candidates(normal_mm):
        try:
            _value(doc, "ShowNamedView2", vname, -1)
        except Exception:  # noqa: BLE001
            continue
        try:
            _clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
        if _select_face_at(doc, point_mm, append=append, mark=mark):
            return True, vname
    return False, None


def ref_plane_multi(doc, refs: list[dict[str, Any]], flip: bool = False) -> dict[str, Any]:
    """按"参考 + 约束"清单建基准面——对应 SW 对话框里的第一/二/三参考。

    **补的是哪两块**（到 2026-12-14 为止桥里一直没有的能力）：
      ① 中点面 `midplane`(128)：两张**互相平行**的参考面之间的正中面
         （`refs:[{on:"front"},{on:"基准面1","constraint":"midplane"}]` 这种写法不对，
          正确是**两个参考都参与**：第一参考给 `midplane`，第二参考 mark=1）；
      ② 平行 `parallel`(1) / 垂直 `perpendicular`(2) / 相切 `tangent`(32)，
         配 `coincident`(4) 或 `distance`(8) 做第二约束。

    refs 每项：
      `on`      平面名（front/top/right 或 `基准面1`…）
      `axis`    基准轴名（走 SelectByID2 的 AXIS）
      `face_point_mm` + `face_normal`  实体面（按点选面，可带法向做核验）
      `constraint`  parallel/perpendicular/coincident/distance/angle/tangent/project/midplane
      `value`       distance 用 mm、angle 用度，其它约束忽略
    最多 3 个参考，mark 依次 0/1/2——**mark 必须错开，全 0 会一律 `None`**。
    """
    _require_part(doc, "基准面")
    if not isinstance(refs, list) or not refs:
        raise SwError("BAD_REQUEST：refs 要给 1–3 个参考")
    if len(refs) > 3:
        raise SwError("BAD_REQUEST：基准面最多 3 个参考")
    _clear_selection(doc)
    cons: list[tuple[int, float]] = []
    picked: list[str] = []
    keys = {"front": 0, "top": 1, "right": 2, "前视": 0, "上视": 1, "右视": 2}
    for i, ref in enumerate(refs):
        if not isinstance(ref, dict):
            raise SwError(f"BAD_REQUEST：第 {i + 1} 个参考不是对象")
        cname = str(ref.get("constraint") or ("distance" if i == 0 else "coincident")).strip().lower()
        if cname not in _REF_PLANE_CONSTRAINTS:
            raise SwError(
                f"BAD_REQUEST：不认识的约束 {cname!r}（可用："
                f"{', '.join(sorted(_REF_PLANE_CONSTRAINTS))}）"
            )
        cval = _REF_PLANE_CONSTRAINTS[cname]
        axis = str(ref.get("axis") or "").strip()
        face_pt = ref.get("face_point_mm") or ref.get("point_mm")
        on = str(ref.get("on") or "").strip()
        if axis:
            ok = select_by_id2(doc, axis, "AXIS", True if i else False, mark=i)
            label = f"基准轴 {axis}"
        elif face_pt:
            ok = _select_face_at(doc, face_pt, append=(i > 0), mark=i)
            label = f"面 @{face_pt}"
        elif on:
            if on.lower() in keys:
                planes = base_plane_feats(doc, limit=3)
                if not planes:
                    raise SwError("COM_NULL：这个零件里没有基准面")
                on = planes[keys[on.lower()]][0]
            ok = select_by_id2(doc, on, "PLANE", True if i else False, mark=i)
            label = f"基准面 {on}"
        else:
            raise SwError(f"BAD_REQUEST：第 {i + 1} 个参考要给 on / axis / face_point_mm 之一")
        if not ok:
            _clear_selection(doc)
            raise SwError(f"COM_ERROR：选不中第 {i + 1} 个参考（{label}）")
        picked.append(label)
        if cval == 8:
            d = float(ref.get("value", 0.0)) * MM
        elif cval == 16:
            d = float(ref.get("value", 0.0)) * (math.pi / 180.0)
        else:
            d = 0.0
        cons.append((cval, d))
    while len(cons) < 3:
        cons.append((0, 0.0))
    feat = _value(doc.FeatureManager, "InsertRefPlane",
                  cons[0][0], cons[0][1], cons[1][0], cons[1][1], cons[2][0], cons[2][1])
    if feat is None:
        _clear_selection(doc)
        raise SwError(
            "REF_PLANE_FAILED：SolidWorks 没建出基准面。已选的参考："
            + "；".join(f"{p} → 约束 {c}" for p, c in zip(picked, [k for k, _ in cons]))
            + "。常见原因：第二参考与第一参考不平行（中点面要求两参考严格平行）、"
              "相切面不是曲面、mark 没按 0/1/2 错开"
        )
    name = str(_value(feat, "Name"))
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    _clear_selection(doc)
    axes = ref_plane_axes(feat)
    if axes is None:
        try:
            _value(doc, "ForceRebuild3", False)
        except Exception:  # noqa: BLE001
            pass
        axes = ref_plane_axes(feat)
    out = {
        "op": "plane",
        "mode": "multi",
        "refs": [
            {"ref": p, "constraint": _ref_constraint_name(c)}
            for p, c in zip(picked, cons)
        ],
        "name": name,
        "type": kind,
        "axes": axes,
        "newFeatures": [name],
    }
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def _ref_constraint_name(value: int) -> str:
    for k, v in _REF_PLANE_CONSTRAINTS.items():
        if v == int(value):
            return "midplane" if k == "mid" else k
    return "none" if int(value) == 0 else str(value)


_PLANE_STD_NORMALS = {"front": [0.0, 0.0, 1.0], "top": [0.0, 1.0, 0.0], "right": [1.0, 0.0, 0.0]}
_PLANE_KEYS = {"front": 0, "top": 1, "right": 2, "前视": 0, "上视": 1, "右视": 2}


def _ref_plane_of(doc, ref: dict[str, Any]) -> tuple[list[float], float, str]:
    """把一个参考（标准面/自定义面/实体面）解析成 (法向 n, 常数 c, 名字)。

    基准面按 `x·n = c` 表示：标准面 c=0；自定义面 c = origin·n（`ref_plane_axes` 实读）；
    实体面用 `_sketch_face_core` 找面，c = 面中心·n。
    """
    on = str(ref.get("on") or "").strip()
    face_pt = ref.get("face_point_mm") or ref.get("point_mm")
    if face_pt:
        info, _none = _sketch_face_core(doc, point_mm=face_pt, normal=ref.get("face_normal"))
        face = info["face"]
        n = [float(v) for v in (_value(face, "Normal") or [0.0, 0.0, 1.0])]
        norm = math.sqrt(sum(v * v for v in n)) or 1.0
        n = [v / norm for v in n]
        box = list(_value(face, "GetBox") or [])
        if len(box) < 6:
            raise SwError(f"NO_FACE：读不到面 @{face_pt} 的包围盒")
        center = [(box[i] + box[i + 3]) / 2.0 / MM for i in range(3)]
        c = sum(a * b for a, b in zip(n, center))
        return n, c, f"面 @{face_pt}"
    if on.lower() in _PLANE_KEYS:
        n = list(_PLANE_STD_NORMALS[on.lower()])
        return n, 0.0, f"{on}基准面"
    name, feat = _pick_plane(doc, on)
    if feat is not None:
        axes = ref_plane_axes(feat) or {}
    else:
        feat = find_feature(doc, name)
        axes = ref_plane_axes(feat) if feat is not None else {}
    if not axes or not axes.get("n"):
        raise SwError(f"NO_FACE：读不到基准面 {name!r} 的法向（不是自定义基准面？）")
    n = [float(v) for v in axes["n"]]
    o = axes.get("origin_mm") or [0.0, 0.0, 0.0]
    return n, sum(a * b for a, b in zip(n, o)), name


def _offset_plane_from(doc, ref: dict[str, Any], dist_mm: float, label: str) -> dict[str, Any]:
    """从一个参考（面/基准面）沿其法向偏移 dist_mm 建面——只用最稳的 `8=Distance` 路径。"""
    _clear_selection(doc)
    on = str(ref.get("on") or "").strip()
    axis = str(ref.get("axis") or "").strip()
    face_pt = ref.get("face_point_mm") or ref.get("point_mm")
    if face_pt:
        ok = _select_face_at(doc, face_pt, append=False, mark=0)
    elif axis:
        ok = select_by_id2(doc, axis, "AXIS", False, mark=0)
    elif on.lower() in _PLANE_KEYS:
        planes = base_plane_feats(doc, limit=3)
        ok = bool(planes) and select_by_id2(doc, planes[_PLANE_KEYS[on.lower()]][0], "PLANE", False, mark=0)
    else:
        ok = select_by_id2(doc, on, "PLANE", False, mark=0)
    if not ok:
        _clear_selection(doc)
        raise SwError(f"COM_ERROR：选不中基准参考（{label}）")
    # 负距离不能直接传负数：SW 的 `8=Distance` 只吃正数，反向要 OR 上 `256=OptionFlip`。
    # 实测（2026-12-14）：实体面上 `InsertRefPlane(8, -0.02)` 建出来的面仍贴在该面上，
    # 换成 `8|256` + 0.02 才真的偏移出去。
    cval = 8 if abs(float(dist_mm)) >= 1e-12 and float(dist_mm) >= 0 else 0
    if float(dist_mm) < 0:
        cval = 8 | 256
    if abs(float(dist_mm)) < 1e-12:
        raise SwError("BAD_REQUEST：偏移距离为 0（目标面与参考面重合）")
    feat = _value(doc.FeatureManager, "InsertRefPlane", cval, abs(float(dist_mm)) * MM, 0, 0.0, 0, 0.0)
    if feat is None:
        _clear_selection(doc)
        raise SwError(f"REF_PLANE_FAILED：偏移 {dist_mm:.3f} mm 没建出来（参考 {label}）")
    name = str(_value(feat, "Name"))
    _clear_selection(doc)
    axes = ref_plane_axes(feat)
    if axes is None:
        try:
            _value(doc, "ForceRebuild3", False)
        except Exception:  # noqa: BLE001
            pass
        axes = ref_plane_axes(feat)
    out = {
        "op": "plane",
        "base": label,
        "name": name,
        "distanceMm": round(float(dist_mm), 4),
        "axes": axes,
        "newFeatures": [name],
    }
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def ref_plane_midplane(doc, ref_a: dict[str, Any], ref_b: dict[str, Any]) -> dict[str, Any]:
    """两张**平行**参考面之间的中面（"两侧对称"的中点位）。

    为什么不用 `InsertRefPlane(128=MidPlane)`：2026-12-14 在 SW2024 上把 128 放在
    第一/第二/第三约束槽、参考放 mark 0/1 与 1/2 全部试过，能建面的那几组结果都
    **退化成与第一参考重合的面**（实测中面 position 0 而不是 15），建不出来的那几组
    直接返回 None。所以中面按几何算：两平面写成 `x·n = c` 后中面就是 `x·n = (c1+c2)/2`，
    再用最稳的 `8=Distance` 从第一参考偏移 (c_mid − c1) 建面。
    要求两张参考法向平行（|n1·n2| ≥ 0.999），否则报 `NOT_PARALLEL`。
    """
    na, ca, la = _ref_plane_of(doc, ref_a)
    nb, cb, lb = _ref_plane_of(doc, ref_b)
    dot = sum(a * b for a, b in zip(na, nb))
    if abs(dot) < 0.999:
        raise SwError(
            f"NOT_PARALLEL：中点面要求两张参考平行，实测 n1={na} · n2={nb} = {dot:.4f}"
        )
    if dot < 0:
        nb = [-v for v in nb]
        cb = -cb
    c_mid = (ca + cb) / 2.0
    out = _offset_plane_from(doc, ref_a, c_mid - ca, la)
    out["mode"] = "midplane"
    out["refs"] = [la, lb]
    out["planeMm"] = {"c1": round(ca, 4), "c2": round(cb, 4), "cMid": round(c_mid, 4)}
    return out


def ref_plane_through(doc, base: dict[str, Any], point_mm, mode: str = "parallel") -> dict[str, Any]:
    """过一点、与参考面**平行/相切**的基准面（都用"法向偏移"算，不依赖 SW 的约束槽）。

    平行 = 过指定点且与 `base` 平行；相切 = 过曲面上一点且与 `base` 平行
    （切平面在点处的法向就等于 `base` 法向，所以两者数学上是同一件事，
    区别只在验收语境：相切要给出曲面上的点、并核验到轴线距离 = R）。
    """
    n, c, label = _ref_plane_of(doc, base)
    p = [float(v) for v in (point_mm or [])]
    if len(p) < 3:
        raise SwError("BAD_REQUEST：point_mm 要给三点 [x,y,z]（mm）")
    c2 = sum(a * b for a, b in zip(n, p))
    out = _offset_plane_from(doc, base, c2 - c, label)
    out["mode"] = "tangent" if mode == "tangent" else "parallel"
    out["through_mm"] = [round(v, 4) for v in p]
    out["offsetMm"] = round(c2 - c, 4)
    return out


def ref_plane_angle(doc, on: str = "上视", axis: str = "", angle_deg: float = 45.0,
                    flip: bool = False) -> dict[str, Any]:
    """绕基准轴转动出一个**角度基准面**（任意方位的草图面）。

    为什么要有这条路：`ref_plane` 只会"平行偏移"（约束 8=Distance，单引用），
    面+轴+角度（16=Angle 配 4=Coincident，两引用）以前根本没有，
    于是"斜槽/斜筋/斜向草图"只能靠旋转草图轮廓去凑——实测那条路不可靠：
    同一份 60° 矩形在空白件转得对，在实体件退化成 1.05°；
    显式世界坐标的 4 条线也会被 SW 改形（5/6.3 的矩形量出 4.596/4.98/5.329/7.093）。
    换成"先转基准面、再在面上画**轴对齐**矩形"就稳了：60° 键槽 5×40 矩形
    量出 5.0/40.0/5.0/40.0，一次切成功。

    约束常量（swconst.tlb 实读）：1 Parallel / 2 Perpendicular / 4 Coincident /
    8 Distance / 16 Angle / 128 MidPlane。两个引用时 **mark 必须错开 0/1**。
    `angle_deg` 是绕轴的角度（度），`flip` 取反向。
    """
    _require_part(doc, "基准面")
    plane_name, plane_feat = _pick_plane(doc, on)
    axis_name = str(axis or "").strip()
    if not axis_name:
        raise SwError("BAD_REQUEST：角度基准面要给 axis（基准轴名，如 基准轴1）")
    ang = float(angle_deg) * (math.pi / 180.0)
    if abs(ang) < 1e-12:
        raise SwError("BAD_REQUEST：角度不能为 0")
    if flip:
        ang = -ang
    _clear_selection(doc)
    if not select_plane(doc, plane_name, plane_feat):
        raise SwError(f"COM_ERROR：选不中基准面 {plane_name!r}")
    if not select_by_id2(doc, axis_name, "AXIS", True, mark=1):
        _clear_selection(doc)
        raise SwError(f"COM_ERROR：选不中基准轴 {axis_name!r}")
    feat = _value(doc.FeatureManager, "InsertRefPlane", 16, ang, 4, 0.0, 0, 0.0)
    if feat is None:
        _clear_selection(doc)
        raise SwError(
            "REF_PLANE_FAILED：SolidWorks 没建出角度基准面。"
            "三个已知条件：①基准面与基准轴都要被选中（mark 0 和 1）；②角度非 0；"
            "③**基准轴必须落在基准面内**——轴垂直于该面时，绕轴转等于面内自转，"
            "SW 直接返回 None（实测：上视+Z轴 90° 成功 → n=(1,0,0)；前视+Z轴 90° 失败）"
        )
    name = str(_value(feat, "Name"))
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    _clear_selection(doc)
    # 刚建出来的基准面，Transform 有时要等一次重建才可读；读不到就重试一次。
    axes = ref_plane_axes(feat)
    if axes is None:
        try:
            _value(doc, "ForceRebuild3", False)
        except Exception:  # noqa: BLE001
            try:
                doc.EditRebuild3()
            except Exception:  # noqa: BLE001
                pass
        axes = ref_plane_axes(feat)
    out = {
        "op": "plane",
        "mode": "angle",
        "base": plane_name,
        "axis": axis_name,
        "angleDeg": float(angle_deg) * (-1 if flip else 1),
        "name": name,
        "type": kind,
        "axes": axes,
        "newFeatures": [name],
    }
    if axes:
        try:
            out["spatialFrame"] = spatial.frame_from_axes(axes, source="refplane_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def _sketch_to_model(mat16, pts_mm):
    """草图局部 mm 点 → 模型 mm 点。

    ── ArrayData 的真实布局（2026-12-10 连下标 dump 出来的，别再按 4 列切）──
      [0..8]  = 3×3 旋转，**行主序**（r0=d0,d1,d2；r1=d3,d4,d5；r2=d6,d7,d8）
      [9..11] = 平移（米）
      [12..15]= 缩放/尾巴
    上视基准面草图的实测值：旋转 (1,0,0)/(0,0,1)/(0,-1,0)、平移全 0；按 4 列
    切会读到 `(1,0,0,0)`、`(0,1,0,-1)` 这种非正交行，算不了。
    换算：sketch = model × R + t（行向量约定），所以 model = (sketch − t) × R⁻¹。
    """
    r = [mat16[0:3], mat16[3:6], mat16[6:9]]
    t = [mat16[9] / MM, mat16[10] / MM, mat16[11] / MM]
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
           - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))
    if abs(det) < 1e-12:
        raise SwError("COM_ERROR：草图变换矩阵不可逆")
    inv = [
        [(r[1][1] * r[2][2] - r[1][2] * r[2][1]) / det,
         (r[0][2] * r[2][1] - r[0][1] * r[2][2]) / det,
         (r[0][1] * r[1][2] - r[0][2] * r[1][1]) / det],
        [(r[1][2] * r[2][0] - r[1][0] * r[2][2]) / det,
         (r[0][0] * r[2][2] - r[0][2] * r[2][0]) / det,
         (r[0][2] * r[1][0] - r[0][0] * r[1][2]) / det],
        [(r[1][0] * r[2][1] - r[1][1] * r[2][0]) / det,
         (r[0][1] * r[2][0] - r[0][0] * r[2][1]) / det,
         (r[0][0] * r[1][1] - r[0][1] * r[1][0]) / det],
    ]
    out = []
    for raw in pts_mm:
        x, y, z = [float(v) for v in raw] + [0.0] * (3 - len(raw))
        v = (x - t[0], y - t[1], z - t[2])
        out.append([v[0] * inv[0][j] + v[1] * inv[1][j] + v[2] * inv[2][j]
                    for j in range(3)])
    return out


def _sketch_normal(mat16):
    """草图法向在模型空间的单位向量（旋转矩阵第 3 列 = 草图 Z 轴）。"""
    n = (mat16[2], mat16[5], mat16[8])
    ln = math.sqrt(sum(v * v for v in n)) or 1.0
    return tuple(v / ln for v in n)


def plane_on_curve(doc, curve: str = "", point_mm=None, reverse: bool = False) -> dict[str, Any]:
    """过曲线上一点、垂直于该曲线的基准面（弹簧/螺纹的轮廓面）。

    为什么要它：`sweep` 吃曲线时，**轮廓平面不垂直于路径起点，SW 会把轮廓
    正交投影到法平面**，体积按 cosθ 缩水（2026-12-10 实测 V=626.57，理论
    3997.53，比值正好 = cosθ）。有了这张面，Φ3 轮廓扫出来的 V=2248.45，
    理论 2248.61，比值 0.9999。

    ── 破案记录（别重复踩）────────────────────────────────────────────
    1. `InsertRefPlane(2|512, ...)` 单引用（只有曲线）**永远返回 None**，
       把 OptionOriginOnCurve 换到第 2/3 槽位也一样。曲线本身定不了一个面，
       必须再给一个"曲线上的点"。
    2. 真正的坑是 **选择标记**：`SelectByID2` 的 mark 就是引用槽位序号，
       两个引用必须 mark=0 和 mark=1。全部用默认 mark=0 时，SW 认为两个引用
       挤在第 1 槽，直接拒绝（三种约束组合、点/线/螺旋线、3 点定面全 None，
       耗时都是 0.1 s，是这个特征）。mark 改对后一次成功。
    3. 三点定面同理：三个点 mark=0/1/2，`(4,0,4,0,4,0)` 立刻出 `基准面1`。
    4. 点要真在曲线上：这里现开一张 3D 草图放一个点（`EXTSKETCHPOINT`），
       实测可被基准面约束引用。
    5. **那张放点的 3D 草图是强依赖，别删**（2026-12-13 实测 B7）：基准面 →
       轮廓草图 → 扫描是整条下游链，删掉辅助草图会**级联删掉**基准面、轮廓
       草图和扫出来的实体（当时只剩半边，只能重建）。返回体里的
       `helperSketch` 就是它，收尾清场时必须跳过。
    """
    _require_part(doc, "垂直曲线基准面")
    curve = str(curve or "").strip()
    if not curve:
        raise SwError("BAD_REQUEST：plane_on_curve 要给 curve（曲线特征名，如螺旋线）")
    if point_mm is None:
        raise SwError("BAD_REQUEST：要给 point（曲线上的点，mm）—— 曲线自己定不出面")
    px, py, pz = _point(point_mm)  # 米
    sm = doc.SketchManager
    try:
        _value(sm, "Insert3DSketch", True)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：进不了 3D 草图（{type(exc).__name__}: {exc}）") from exc
    try:
        sm.CreatePoint(px, py, pz)
    except Exception as exc:  # noqa: BLE001
        try:
            _value(doc, "InsertSketch2", True)
        except Exception:  # noqa: BLE001
            pass
        raise SwError(f"COM_ERROR：3D 草图画点失败（{exc}）") from exc
    _value(doc, "InsertSketch2", True)  # 退出 3D 草图

    # 记下这张放点的辅助草图名：它是基准面的强依赖，删它会级联删掉
    # 基准面 / 轮廓草图 / 扫描（见 docstring 第 5 条）。
    helper = ""
    try:
        last = doc.Extension.GetLastFeatureAdded
        if last is not None and str(_value(last, "GetTypeName2")) == "3DProfileFeature":
            helper = str(_value(last, "Name"))
    except Exception:  # noqa: BLE001
        helper = ""

    _clear_selection(doc)
    curve_kind = ""
    for kind in ("REFERENCECURVES", "REFCURVE", "SKETCH"):
        if select_by_id2(doc, curve, kind, append=False, mark=0):
            curve_kind = kind
            break
    if not curve_kind:
        raise SwError(f"SELECT_FAILED：选不中曲线 {curve!r}（REFERENCECURVES/REFCURVE/SKETCH 都试过）")
    try:
        point_ok = bool(doc.Extension.SelectByID2(
            "", "EXTSKETCHPOINT", px, py, pz, True, 1, empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"SELECT_FAILED：选不中曲线上的点（{exc}）") from exc
    if not point_ok:
        raise SwError(
            "SELECT_FAILED：选不中 (%.4f, %.4f, %.4f) mm 处的草图点，"
            "确认这个点确实落在曲线上" % (px / MM, py / MM, pz / MM))

    # 2 = Perpendicular，4 = Coincident；引用靠 mark 0/1 对齐这两个槽位
    feat = _value(doc.FeatureManager, "InsertRefPlane", 2, 0.0, 4, 0.0, 0, 0.0)
    if feat is None:
        raise SwError(
            "REF_PLANE_FAILED：垂直基准面没建出来。两个引用必须一个 mark=0"
            "（曲线）一个 mark=1（点），且点要在曲线上"
        )
    name = str(_value(feat, "Name"))
    kind = ""
    try:
        kind = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        kind = ""
    if kind and kind != "RefPlane":
        rollback(doc, [name])
        raise SwError(f"REF_PLANE_FAILED：建出来的不是基准面（{name} 类型 {kind}）")
    return {
        "op": "plane",
        "mode": "perpendicular",
        "base": curve,
        "curveKind": curve_kind,
        "name": name,
        "type": kind,
        "helperSketch": helper,
        "pointMm": [round(px / MM, 6), round(py / MM, 6), round(pz / MM, 6)],
        "message": "基准面 %s：过 (%.3f, %.3f, %.3f) mm，垂直于 %s（辅助草图 %s 不可删）"
                   % (name, px / MM, py / MM, pz / MM, curve, helper or "?"),
    }


def _sketch_seg_count(sm) -> int | None:
    """当前草图里的段数（阵列前后对账用）。读不到就回 None。"""
    try:
        sk = _value(sm, "ActiveSketch")
        segs = _value(sk, "GetSketchSegments")
        return len(segs) if segs is not None else 0
    except Exception:  # noqa: BLE001
        return None


def _sketch_pattern(sm, doc, entity_segments, entities, spec: dict[str, Any]) -> dict[str, Any]:
    """草图阵列（ISketchManager.CreateLinear/CircularSketchStepAndRepeat）。

    和特征阵列（feat_pattern）是两回事：这里是**在草图里复制图元**，出草图时
    一个特征、一条轮廓；特征阵列复制的是已经长出来的实体。做波纹管这类"沿轴
    一串相同单元"的件，草图阵列后一次旋转/拉伸就能得到连续无缝的一体件，
    不用靠相邻实体贴合（贴合处会留成多实体）。

    spec:
      type          "linear" | "circular"
      linear:       count_x（默认取 count）、count_y、spacing_x/spacing（mm）、
                    spacing_y（mm）、angle_x/angle_y（度）
      circular:     radius（mm）、angle（度，默认 360）、count、
                    spacing_deg（相邻实例夹角，度；不给就按等分算）、
                    rotate_instances（默认 true）
      seeds         参与复制的 entity 下标列表；不给就用除 centerline 外的全部图元
      skip          要跳过的实例序号（从 1 计），给 [2,3] 会拼成 "2,3"
    单位：SW 草图阵列的间距/半径收**模型单位**（本机 mm），角度收弧度。
    实测签名（tlb 直读）：`CreateLinearSketchStepAndRepeat(
      NumX(I4), NumY(I4), SpacingX(R8), SpacingY(R8), AngleX(R8), AngleY(R8),
      DeleteInstances(BSTR!), XSpacingDim/…(BOOL))`；
    `CreateCircularSketchStepAndRepeat(ArcRadius(R8), ArcAngle(R8), PatternNum(I4),
      PatternSpacing(R8 = **相邻夹角弧度**), PatternRotate(BOOL),
      DeleteInstances(BSTR!), …)`。
    `DeleteInstances` 是字符串不是布尔：传 True/False 会被当成怪字符串，直接给 ""。
    """
    if not isinstance(spec, dict):
        raise SwError("BAD_REQUEST：pattern 必须是对象")
    kind = str(spec.get("type", "linear")).strip().lower()
    if kind in ("linear", "rect", "linearrect", "linear_x"):
        kind = "linear"
    elif kind in ("circular", "polar", "circ", "circle"):
        kind = "circular"
    else:
        raise SwError("BAD_REQUEST：pattern.type 只能是 linear / circular，收到 %r"
                      % spec.get("type"))

    seeds = spec.get("seeds")
    if seeds:
        idx: list[int] = []
        for raw in seeds:
            try:
                idx.append(int(raw))
            except Exception:  # noqa: BLE001
                raise SwError("BAD_REQUEST：pattern.seeds 里只能放 entity 下标整数")
    else:
        idx = []
        for i, raw in enumerate(entities or []):
            t = str((raw or {}).get("type", "")).strip().lower()
            # 中心线不参与阵列：复制出来只多几条轴，还会把旋转轴搞乱
            if t and t != "centerline":
                idx.append(i)
    if not idx:
        raise SwError("BAD_REQUEST：草图阵列没有种子图元（entities 是空的？）")

    _clear_selection(doc)
    picked = 0
    for i in idx:
        if i < 0 or i >= len(entity_segments):
            raise SwError("BAD_REQUEST：pattern.seeds 下标 %d 超出图元范围（共 %d 个）"
                          % (i, len(entity_segments)))
        for seg in entity_segments[i] or []:
            try:
                ok = bool(_value(seg, "Select", True))
            except Exception as exc:  # noqa: BLE001
                raise SwError("SELECT_FAILED：选不中草图段（%s: %s）"
                              % (type(exc).__name__, exc)) from exc
            if ok:
                picked += 1
    if not picked:
        raise SwError("SELECT_FAILED：草图阵列一个段都没选上，SW 会当成空阵列")

    before = _sketch_seg_count(sm)
    # DeleteInstances 是 BSTR（"2,3" 这种要跳过的实例序号），不是布尔
    skip = spec.get("skip") or []
    delete = ",".join(str(int(x)) for x in skip)
    if kind == "linear":
        nx = int(spec.get("count_x", spec.get("count", 2)) or 2)
        ny = int(spec.get("count_y", 1) or 1)
        if nx < 1 or ny < 1 or nx * ny < 2:
            raise SwError("BAD_REQUEST：线性数组 count_x*count_y 至少 ＝2")
        sx = float(spec.get("spacing_x", spec.get("spacing", 10.0))) * MM
        sy = float(spec.get("spacing_y", 0.0)) * MM
        ax = math.radians(float(spec.get("angle_x", 0.0) or 0.0))
        ay = math.radians(float(spec.get("angle_y", 0.0) or 0.0))
        res = _value(sm, "CreateLinearSketchStepAndRepeat",
                     nx, ny, sx, sy, ax, ay, delete,
                     False, False, False, False, False)
        info = {"type": "linear", "count_x": nx, "count_y": ny,
                "spacing_x": sx / MM, "spacing_y": sy / MM,
                "angle_x": math.degrees(ax), "angle_y": math.degrees(ay)}
    else:
        angle_deg = float(spec.get("angle", 360.0) or 360.0)
        num = int(spec.get("count", spec.get("number", 4)) or 4)
        if num < 2:
            raise SwError("BAD_REQUEST：圆周数组 count 至少 2")
        cx, cy, cz = _xy(spec.get("center", [0.0, 0.0, 0.0]))
        # 相邻夹角：给了就用，不给按等分算（整圈 angle/count，末个不压在种子上）
        if spec.get("spacing_deg") is not None:
            spacing_deg = float(spec["spacing_deg"])
        elif abs(angle_deg - 360.0) < 1e-6:
            spacing_deg = angle_deg / num
        else:
            spacing_deg = angle_deg / max(num - 1, 1)
        # 不用 CreateCircularSketchStepAndRepeat：实测它的圆弧中心不由选择集决定，
        # 而是落在「种子 + ArcRadius·(+X)」，Ø8 孔在 (25,0) 的件会被绕到 (50,0)，
        # 选不选中心点都一样（2026-12-14 三组消融）。改用 RotateOrCopy3DAboutVector
        # ——绕任意基点/轴复制，位置与解析值完全一致。
        res = _value(sm, "RotateOrCopy3DAboutVector",
                     True, num - 1, False,
                     cx * MM, cy * MM, cz * MM,
                     0.0, 0.0, 1.0,
                     math.radians(spacing_deg))
        info = {"type": "circular", "count": num, "angle": angle_deg,
                "spacing_deg": round(spacing_deg, 4),
                "center": [round(cx, 3), round(cy, 3), round(cz, 3)],
                "api": "RotateOrCopy3DAboutVector"}
    after = _sketch_seg_count(sm)
    info.update({"seeds": picked, "skip": delete,
                 "segmentsBefore": before, "segmentsAfter": after})
    # 段数没涨说明 SW 把阵列吃掉了（种子没选中/间距 0），别让调用方拿着一个
    # 单波草图去旋转。
    if before is not None and after is not None and after <= before:
        raise SwError("SKETCH_PATTERN_FAILED：草图阵列后段数没变化（%s → %s），"
                      "检查 spacing/radius 是否为 0、种子是否被选中" % (before, after))
    return info


def sketch(doc, on: str = "front", entities: list[dict[str, Any]] | None = None,
           constraints: list[dict[str, Any]] | None = None,
           dimensions: list[dict[str, Any]] | None = None,
           pattern: dict[str, Any] | None = None,
           rotate_deg: float | None = None) -> dict[str, Any]:
    """在基准面上画草图并退出草图（退出后草图是选中态，直接可以拉伸）。

    constraints 可选，在退出草图前加几何关系（相切/同心/共线等），
    格式见 _apply_sketch_constraints。
    dimensions 可选，在退出草图前加驱动尺寸（半径/直径/长度/水平/竖直/
    距离/角度），格式见 _apply_sketch_dimensions。
    pattern 可选，**草图阵列**（不是特征阵列），在退出草图前复制图元，
    格式见 _sketch_pattern。
    rotate_deg 可选，画完图元后把**当前草图所有实体**绕草图原点旋转这个角度。

    为什么需要 rotate_deg（2026-12-14 实测）：SW 的草图自动推理会把
    **旋转矩形**的两条边拉成水平/竖直（取 60° 键槽矩形时，3.3 mm 的
    宽度被改成 4.33 mm，周长 16.6→18.66，导致 cut 轮廓与预期不符、甚至
    报 COM_NULL）。关 swSketchInference/HV 捕捉这几个系统开关（249/275/95）
    实测无效。可行做法：**先画轴对齐矩形**（推理不会改它，实测 20×10 精确
    得出 4 段 60 mm），再调用 IModelDoc2::SketchModifyRotate 整张草图旋转。
    """
    _require_part(doc, "草图")
    # T30：画前预检（圆弧三点是否可解、方向/扫角、开放轮廓如实报告），
    # 参数级错误在 InsertSketch 之前就拦住，不把 SW 留在草图模式里。
    try:
        spatial_precheck = spatial.precheck_entities(entities or [])
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
    if not spatial_precheck["ok"]:
        raise SwError("SPATIAL_PRECHECK_FAILED：%s"
                      % "；".join(spatial_precheck["errors"]))
    # 3D 草图（2026-12-14 起）：on="3d" 走 Insert3DSketch，不选基准面、不投影。
    # 3D 样条（spline3）必须在这里画——二维草图里 CreateSpline3 什么都生不出来。
    is_3d = str(on or "").strip().lower() in ("3d", "3dsketch", "3d_sketch", "three_d")
    if is_3d:
        plane_name, plane_feat = "3D草图", None
        projected = entities or []
        _clear_selection(doc)
    else:
        plane_name, plane_feat = _pick_plane(doc, on)
        # 方向 A：两道校验是纯计算，必须在 InsertSketch 之前跑完——一旦进草图再抛错，
        # SW 就停在草图模式里，后续所有 op 全废。projected 仍是纯数据，
        # _draw_entities(sm, projected) 用法不变。
        # 自定义基准面（基准面1 这类）拿不到固定投影规则，只能进草图后用
        # ModelToSketchTransform 换算；projected 先留 None 当标记。
        if _plane_keyword(plane_name) is not None:
            projected = _project_entities(entities or [], plane_name)
        else:
            projected = None
        _clear_selection(doc)
        if not select_plane(doc, plane_name, plane_feat):
            raise SwError(f"COM_ERROR：选不中基准面 {plane_name!r}")
    sm = doc.SketchManager
    # 进/出草图用的是同一对方法：2D 走 InsertSketch，3D 走 Insert3DSketch。
    sketch_io_key = "Insert3DSketch" if is_3d else "InsertSketch"
    try:
        _value(sm, sketch_io_key, True)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：进不了草图（{type(exc).__name__}: {exc}）") from exc
    active = None
    try:
        active = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        active = None
    if active is None:
        raise SwError(
            f"COM_ERROR：草图没开始（基准面 {plane_name!r} 可能没选中）。"
            "SW 里如果有未完成的草图或正在等对话框，也会这样"
        )
    try:
        mat16 = _sketch_matrix(sm)
    except Exception:  # noqa: BLE001
        mat16 = None
    active_sketch_name = _sketch_object_name(active)
    if projected is None:
        # 自定义基准面：这一步才拿得到真实变换（垫在 InsertSketch 之后，
        # 失败一律退出草图 + 回滚半成品，别把文档留在草图模式）
        if mat16 is None:
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            raise SwError(
                "SKETCH_TRANSFORM_FAILED：基准面 %r 上读不到草图变换，"
                "模型坐标无法换算成草图局部坐标；可改用 2 维草图坐标"
                % plane_name)
        try:
            projected = _project_entities_via_transform(entities or [], mat16)
        except SwError:
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    rollback(doc, [str(_value(junk, "Name"))])
            except Exception:  # noqa: BLE001
                pass
            raise
    try:
        counts, entity_segments = _draw_entities(sm, projected)
    except SwError:
        try:
            _value(sm, sketch_io_key, True)  # 退出，别把 SW 留在草图里
        except Exception:  # noqa: BLE001
            pass
        # 半成品草图不要留在树里（用 GetLastFeatureAdded，别读整棵树）
        try:
            junk = _value(doc.Extension, "GetLastFeatureAdded")
            if junk is not None:
                rollback(doc, [str(_value(junk, "Name"))])
        except Exception:  # noqa: BLE001
            pass
        raise
    constraints_result = None
    rotate_result = None
    if rotate_deg:
        # 整张草图绕原点旋转，用于画"轴对齐再转角度"的旋转轮廓（见函数 docstring）
        try:
            # SketchModifyRotate 只转**选中**的图元：不选就只动上一次画完还亮着的那条线，
            # 轮廓会变成一个奇怪的斜梯形（2026-12-14 实测：宽 5 的槽变成 5.19 的歪槽）。
            active_sk = _value(sm, "ActiveSketch")
            for seg in _value(active_sk, "GetSketchSegments") or []:
                try:
                    _value(seg, "Select4", True, None)
                except Exception:  # noqa: BLE001
                    _value(seg, "Select2", True, 0)
            # SketchModifyRotate(CenterX, CenterY, Angle)：只有 3 个参数（2026-12-14 从 sldworks.tlb 查到），
            # 角度是弧度，中心点用草图原点。
            _value(doc, "SketchModifyRotate", 0.0, 0.0,
                   math.radians(float(rotate_deg)))
            _clear_selection(doc)
            rotate_result = float(rotate_deg)
        except Exception as exc:  # noqa: BLE001
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    rollback(doc, [str(_value(junk, "Name"))])
            except Exception:  # noqa: BLE001
                pass
            raise SwError(
                f"SKETCH_ROTATE_FAILED：草图旋转失败（{type(exc).__name__}: {exc}）"
            ) from exc
    if constraints:
        try:
            constraints_result = _apply_sketch_constraints(
                doc, sm, entity_segments, constraints,
                sketch_name=active_sketch_name or None)
        except SwError:
            # 约束参数非法：退出并回滚半成品草图，与画实体失败同处理
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    rollback(doc, [str(_value(junk, "Name"))])
            except Exception:  # noqa: BLE001
                pass
            raise
    dimensions_result = None
    if dimensions:
        try:
            dimensions_result = _apply_sketch_dimensions(
                doc, entity_segments, dimensions,
                sm=sm, sketch_name=active_sketch_name or None)
        except SwError:
            # 尺寸参数非法：退出并回滚半成品草图，与约束失败同处理
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    rollback(doc, [str(_value(junk, "Name"))])
            except Exception:  # noqa: BLE001
                pass
            raise
    pattern_result = None
    if pattern:
        try:
            pattern_result = _sketch_pattern(sm, doc, entity_segments, projected, pattern)
        except SwError:
            # 阵列失败：退出并回滚半成品草图，与约束/尺寸失败同处理
            try:
                _value(sm, sketch_io_key, True)
            except Exception:  # noqa: BLE001
                pass
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    rollback(doc, [str(_value(junk, "Name"))])
            except Exception:  # noqa: BLE001
                pass
            raise
    _value(sm, sketch_io_key, True)
    # 退出后直接问"最后加的特征是谁"，不再做前后树差集
    # （螺旋线在场时一次 tree_items 实测 40–300 s）
    new_sketch = ""
    sketch_type = ""
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
        if feat is not None:
            sketch_type = str(_value(feat, "GetTypeName2"))
            # 2D 草图是 ProfileFeature；3D 草图是 3DSketch（2026-12-14 实测），
            # 所以按"类型名里带 Sketch/Profile"认，别只认 ProfileFeature。
            if sketch_type == "ProfileFeature" or "Sketch" in sketch_type or "Profile" in sketch_type:
                new_sketch = str(_value(feat, "Name"))
    except Exception:  # noqa: BLE001
        new_sketch = ""
    if not new_sketch:
        raise SwError(
            "COM_ERROR：草图退出后没拿到新草图特征（最后特征类型 %r）" % (sketch_type or "未知"))
    result = {
        "op": "sketch",
        "on": plane_name,
        "name": new_sketch,
        "entities": counts,
        "segments": sum(counts.values()),
        "constraints": constraints_result,
        "dimensions": dimensions_result,
        "pattern": pattern_result,
        "rotateDeg": rotate_result,
        "spatialPrecheck": spatial_precheck,
    }
    if mat16:
        # transform 是草图坐标系（16 double，m 单位）——螺旋线靠它算起点，
        # originMm 是同一个原点换算成 mm，给人看。
        result["transform"] = mat16
        try:
            result["spatialFrame"] = spatial.frame_from_transform(
                mat16, source="sketch_active_transform")
        except spatial.SpatialError as exc:
            result["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
        try:
            o, pu, pv, pn = _sketch_to_model(
                mat16, [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
            result["originMm"] = [round(v, 6) for v in o]
            # 2026-12-23：把草图局部轴显式翻成模型坐标（mm），每条轴是单位方向。
            # 偏移基准面（尤其 top/right）的局部 u/v 常与标准面反向，2D entities
            # 按 (u,v) 直接落进草图，调用方拿这个字段就不必靠拉伸后包围盒猜方向。
            result["axes"] = {
                "origin_mm": [round(v, 6) for v in o],
                "u": [round(pu[i] - o[i], 6) for i in range(3)],
                "v": [round(pv[i] - o[i], 6) for i in range(3)],
                "n": [round(pn[i] - o[i], 6) for i in range(3)],
                "convention": "sketch local (a,b) -> model = origin_mm + a*u + b*v",
                "input2d": ("model_plane_xy（front: x,y / top: x,z / right: y,z）"
                            if not is_3d and _plane_keyword(plane_name) is not None
                            else "sketch_local_uv（自定义/偏移基准面按草图局部 u,v 直落）"),
            }
        except Exception:  # noqa: BLE001
            pass
    return result


# ------------------------------------------------- 面上草图（sw_forge_sketch_face）

def _sketch_face_core(doc, point_mm=None, normal=None):
    """按法向/最近点在实体上找面，返回 (face, info)。找不到抛 SwError。"""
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
                    faces.append({
                        "face": face,
                        "box_mm": [v / MM for v in box],
                        "center_mm": [v / MM for v in center],
                        # Face.Normal 本来就是单位向量（无长度单位），别再除 MM：
                        # 除过之后变成 ×1000，dot 恒远大于 0.98，法向核验等于失效。
                        "normal": list(n),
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

    scored = []
    for f in faces:
        score = 0.0
        if normal is not None:
            n = _pt(normal)
            fn = f["normal"]
            dot = abs(fn[0] * n[0] + fn[1] * n[1] + fn[2] * n[2])
            if dot < 0.98:
                continue
            score += dot
        if point_mm is not None:
            # 点到面的包围盒表面的距离（点在盒内/盒面上记 0），比"到面心距离"
            # 稳：给顶面中心 [0,10,0] 时，前视面（点恰在其边界上）不会抢在顶面前。
            bx = f["box_mm"]
            p = _pt(point_mm)
            dx = max(bx[0] - p[0], 0.0, p[0] - bx[3])
            dy = max(bx[1] - p[1], 0.0, p[1] - bx[4])
            dz = max(bx[2] - p[2], 0.0, p[2] - bx[5])
            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            # 距离为主项（权重 1/mm），面积做平分时的次级项：大面优先
            area = max((bx[3] - bx[0]) * (bx[4] - bx[1]), 1e-9)
            score = score - dist + math.log(area) * 1e-3
        scored.append((score, f))

    if not scored:
        raise SwError("NO_FACE：没有面的法向与给定法向一致（点积 > 0.98）")
    scored.sort(key=lambda t: t[0], reverse=True)
    return scored[0][1], None


def _sketch_matrix(sm):
    """读活动草图的 ModelToSketchTransform（16 double，行主序，行向量约定）。"""
    active = None
    try:
        active = _value(sm, "ActiveSketch")
    except Exception:  # noqa: BLE001
        active = None
    if active is None:
        raise SwError("COM_ERROR：草图没开始（面可能没选中）")
    try:
        mat = _value(active, "ModelToSketchTransform")
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：拿不到 ModelToSketchTransform（{exc}）") from exc
    data = list(_value(mat, "ArrayData") or [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
    if len(data) != 16:
        raise SwError(f"COM_ERROR：ModelToSketchTransform.ArrayData 长度 {len(data)} ≠ 16")
    return data


def _model_to_sketch_local(mat16, pts_mm):
    """模型空间 mm 点 → 草图局部 mm 点。

    矩阵本身用米、点用 mm，所以平移先 `/MM` 换成 mm 再算；行向量约定：
    sketch = model × R + t。**布局按 `_sketch_to_model` 的实测结论**：[0..8] 是
    3×3 旋转（行主序）、[9..11] 是平移。早先按 4 列切（`mat16[i*4:i*4+4]`）读到的是
    错行、平移被当成 1 米；另有 `x/MM` 把 mm 放大 1000 倍的老毛病，靠结尾 `*MM`
    勉强抵消、但让平移彻底失效（纯旋转面看着对，一换面就错位）。2026-12-10 一起改正。
    """
    r = [mat16[0:3], mat16[3:6], mat16[6:9]]
    t = [mat16[9] / MM, mat16[10] / MM, mat16[11] / MM]
    out = []
    for raw in pts_mm:
        x, y, z = [float(v) for v in raw] + [0.0] * (3 - len(raw))
        out.append([x * r[0][j] + y * r[1][j] + z * r[2][j] + t[j]
                    for j in range(3)])
    return out


def sketch_on_face(doc, point_mm=None, normal=None, entities=None, constraints=None,
                    dimensions=None):
    """在实体面上画草图并退出（2.1 面上草图）。

    流程：找面 → 选中 → InsertSketch(True) → 读 ModelToSketchTransform →
    模型坐标投影成草图局部坐标 → _draw_entities 画 → 加约束 → 退出。
    """
    _require_part(doc, "面上草图")
    # T30：与 sketch 同一套写前预检，参数错误不进入面上草图。
    try:
        spatial_precheck = spatial.precheck_entities(entities or [])
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
    if not spatial_precheck["ok"]:
        raise SwError("SPATIAL_PRECHECK_FAILED：%s"
                      % "；".join(spatial_precheck["errors"]))
    found, err = _sketch_face_core(doc, point_mm, normal)
    if found is None:
        raise SwError(err or "NO_FACE")
    face = found["face"]
    _clear_selection(doc)
    picked = False
    try:
        picked = bool(face.Select4(False, VARIANT(pythoncom.VT_DISPATCH, None)))
    except Exception:  # noqa: BLE001
        picked = False
    if not picked:
        try:
            picked = bool(face.Select2(False, 0))
        except Exception:  # noqa: BLE001
            picked = False
    if not picked:
        raise SwError("COM_ERROR：选不中目标面")
    sm = doc.SketchManager
    try:
        _value(sm, "InsertSketch", True)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：进不了面上草图（{type(exc).__name__}: {exc}）") from exc
    active_sketch_name = _sketch_object_name(_value(sm, "ActiveSketch"))
    mat16 = None
    try:
        mat16 = _sketch_matrix(sm)
        projected = []
        for raw in entities or []:
            item = dict(raw)
            for field in ("from", "to", "through", "corner", "opposite", "center", "point",
                      "major_point", "minor_point"):
                if field in item and isinstance(item[field], (list, tuple)):
                    vals = [float(v) for v in item[field]] + [0.0] * (3 - len(item[field]))
                    item[field] = _model_to_sketch_local(mat16, [vals[:3]])[0]
            if "points" in item:
                item["points"] = _model_to_sketch_local(
                    mat16, [[float(v) for v in p][:3] + [0.0] * (3 - len(p)) for p in item["points"]])
            projected.append(item)
        counts, entity_segments = _draw_entities(sm, projected)
    except SwError:
        try:
            _value(sm, "InsertSketch", True)  # 退出，别把 SW 留在草图里
        except Exception:  # noqa: BLE001
            pass
        leftover = []
        try:
            junk = _value(doc.Extension, "GetLastFeatureAdded")
            if junk is not None:
                leftover = [str(_value(junk, "Name"))]
        except Exception:  # noqa: BLE001
            leftover = []
        if leftover:
            rollback(doc, leftover)
        raise
    constraints_result = None
    if constraints:
        try:
            constraints_result = _apply_sketch_constraints(
                doc, sm, entity_segments, constraints,
                sketch_name=active_sketch_name or None)
        except SwError:
            try:
                _value(sm, "InsertSketch", True)
            except Exception:  # noqa: BLE001
                pass
            leftover = []
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    leftover = [str(_value(junk, "Name"))]
            except Exception:  # noqa: BLE001
                leftover = []
            if leftover:
                rollback(doc, leftover)
            raise
    dimensions_result = None
    if dimensions:
        try:
            dimensions_result = _apply_sketch_dimensions(
                doc, entity_segments, dimensions,
                sm=sm, sketch_name=active_sketch_name or None)
        except SwError:
            try:
                _value(sm, "InsertSketch", True)
            except Exception:  # noqa: BLE001
                pass
            leftover = []
            try:
                junk = _value(doc.Extension, "GetLastFeatureAdded")
                if junk is not None:
                    leftover = [str(_value(junk, "Name"))]
            except Exception:  # noqa: BLE001
                leftover = []
            if leftover:
                rollback(doc, leftover)
            raise
    _value(sm, "InsertSketch", True)
    # 同 sketch()：退出后直接问最后特征，不做树差集（固态件在场时一次读树 ~200 s）
    new_sketch = ""
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
        if feat is not None and str(_value(feat, "GetTypeName2")) == "ProfileFeature":
            new_sketch = str(_value(feat, "Name"))
    except Exception:  # noqa: BLE001
        new_sketch = ""
    if not new_sketch:
        raise SwError("COM_ERROR：面上草图退出后没拿到新草图特征（最后特征不是草图）")
    out = {
        "op": "sketch_face",
        "face_normal": found["normal"],
        "face_center_mm": found["center_mm"],
        "name": new_sketch,
        "entities": counts,
        "segments": sum(counts.values()),
        "constraints": constraints_result,
        "dimensions": dimensions_result,
        "spatialPrecheck": spatial_precheck,
    }
    if mat16:
        try:
            out["spatialFrame"] = spatial.frame_from_transform(
                mat16, source="sketch_face_active_transform")
        except spatial.SpatialError as exc:
            out["spatialFrameError"] = "%s：%s" % (exc.code, exc.message)
    return out


def _profile_spatial_frame(profile) -> dict[str, Any] | None:
    """T30：草图特征的 ModelToSketchTransform → 草图在模型里的标准 Frame（mm）。"""
    if profile is None:
        return None
    try:
        sketch = _value(profile, "GetSpecificFeature2")
        mat = _value(sketch, "ModelToSketchTransform")
        data = [float(v) for v in (_value(mat, "ArrayData") or [])]
        return spatial.frame_from_model_to_sketch(data, source="profile_model_to_sketch")
    except Exception:  # noqa: BLE001
        return None


def _resolve_spatial_direction(reverse: bool, direction: Any,
                               frame: dict[str, Any] | None,
                               base_axis: str = "+n") -> tuple[bool, dict[str, Any] | None]:
    """T30：direction（+n/-n/+u…/世界轴/矢量）优先于老 reverse；非法方向写前阻断。"""
    if direction is None:
        return bool(reverse), None
    try:
        resolved = spatial.resolve_linear_direction(direction, frame, base_axis)
    except spatial.SpatialError as exc:
        raise SwError("%s：%s" % (exc.code, exc.message)) from exc
    return bool(resolved["reverse"]), resolved


def _read_definition_reverse(feature) -> bool | None:
    """从特征定义回读反向位（只读、尽力而为；读不到返回 None，不猜）。

    2026-12-26 实机复核（SW 2025）：IExtrudeFeatureData2 / IRevolveFeatureData2
    的正式属性名是 ``ReverseDirection``；旧代码写成 ``ReverseDir`` 会导致
    GetDefinition 成功但取属性失败，回执一直是 readbackReverse=null。
    ``ReverseDir`` 仅作兼容兜底。
    """
    if feature is None:
        return None
    for getter in ("GetDefinition", "GetSpecificFeature2"):
        try:
            data = _value(feature, getter)
        except Exception:  # noqa: BLE001
            continue
        if data is None:
            continue
        for prop in ("ReverseDirection", "ReverseDir"):
            try:
                return bool(_value(data, prop))
            except Exception:  # noqa: BLE001
                continue
    return None


def _extrusion_args(*, single: bool, end1: int, end2: int, depth: float,
                    reverse: bool, merge: bool, draft_deg: float) -> tuple:
    # Dchk1（index 7）= "draft outward" 开关：SW 只在它为 True 时才应用
    # DraftAngle1。原先恒 False，导致 draft_deg 是静默空操作（真机实测：
    # 带 6.34° draft 与不带 draft 的体积完全相同）。有拔模角（任意符号）时打开它。
    # 实测：正角度=远离草图方向收窄；负角度=远离草图方向放宽（用于上宽下窄）。
    dchk1 = draft_deg != 0.0
    # 2026-12-08 真机消融（单变量，菱形截面 d=35）：
    #   1. `Flip`（index 1）对方向**完全无效**——Flip=T 与 Flip=F 的 V 与 z 范围
    #      一模一样。真正翻转方向的是 `Dir`（index 2）：Dir=T 使 z 从 [0,35] 变
    #      [-35,0]。原先 reverse 接到了 Flip 上，所以 reverse 一直是空操作。
    #   2. `Dang1` 要的是**弧度**。原先直接把 draft_deg 塞进去，45° 被当成 45rad
    #      截断处理，拔模角永远不是用户要的那个值。
    return (
        single, False, reverse,
        end1, end2,
        depth, depth if not single else 0.0,
        dchk1, False, False, False,
        math.radians(draft_deg), 0.0,
        False, False, False, False,
        merge, True, True,
        0, 0.0, False,
    )


def _cut_args(*, single: bool, end1: int, end2: int, depth: float, reverse: bool,
              draft_deg: float) -> tuple:
    # 同 _extrusion_args：Dchk1 为 True 才应用拔模角，否则 draft_deg 静默无效；
    # reverse 走 Dir（index 2）而不是 Flip；Dang1 必须是弧度。
    dchk1 = draft_deg != 0.0
    return (
        single, False, reverse,
        end1, end2,
        depth, depth if not single else 0.0,
        dchk1, False, False, False,
        math.radians(draft_deg), 0.0,
        False, False, False, False,
        False,  # NormalCut
        True, True,
        False, False, False,
        0, 0.0, False,
        True,
    )


def extrude(
    doc,
    sketch_name: str = "",
    depth_mm: float = 10.0,
    end: str = "blind",
    cut: bool = False,
    reverse: bool = False,
    merge: bool = True,
    draft_deg: float = 0.0,
    one_way: bool = False,
    direction: Any = None,
) -> dict[str, Any]:
    """拉伸/切除。cut=True 时用的是切除配方（Sd=False，两侧同端条件）。

    one_way=True（仅 cut 有意义）：优先按**单向**切（Sd=True，只朝草图法向一侧）。
    2026-12-13 实机教训：老配方 Sd=False 且 T1=T2=blind、D1=D2=depth，等于
    从草图两侧各切 depth——三通内孔那一刀因此打穿了对面壁（体积少 8 264 mm³）。
    需要单向开孔时传 one_way=true，或干脆用 end="through_all"。
    """
    _require_part(doc, "拉伸")
    end = (end or "blind").strip().lower()
    if end not in END_CONDITIONS:
        raise SwError(
            f"BAD_REQUEST：end 只能是 {sorted(END_CONDITIONS)}，收到 {end!r}"
        )
    cond = END_CONDITIONS[end]
    if end == "blind" and float(depth_mm) <= 0:
        raise SwError("BAD_REQUEST：blind 拉伸/切除需要正的 depth（mm）")

    profile = find_feature(doc, sketch_name) if sketch_name else None
    if sketch_name and profile is None:
        raise SwError(f"NO_ACTIVE_DOC：找不到草图 {sketch_name!r}")
    if profile is None:
        sketches = [feat for _name, kind, feat in tree_items(doc) if kind == "ProfileFeature"]
        if not sketches:
            raise SwError("NO_ACTIVE_DOC：这个零件里没有草图可拉伸")
        profile = sketches[-1]
    try:
        profile_name = str(_value(profile, "Name"))
    except Exception:  # noqa: BLE001
        profile_name = sketch_name
    spatial_frame = _profile_spatial_frame(profile)
    requested_reverse, resolved_direction = _resolve_spatial_direction(
        reverse, direction, spatial_frame, "+n")
    _clear_selection(doc)
    if not _select(profile):
        raise SwError("COM_ERROR：选不中草图")
    depth = float(depth_mm) * MM
    fm = doc.FeatureManager
    feature = None
    attempts: list[str] = []
    used_reverse = bool(requested_reverse)
    used_single = None
    used_method = ""
    if cut:
        end1 = END_THROUGH_ALL if cond == END_THROUGH_ALL_BOTH else cond
        # 面上草图（sketch_on_face）的法向指向实体外，through_all 朝外切不到
        # 任何料——SW 直接返回空（真机实测）。reverse（Dir=T）对 cut4 无效，
        # 材料在内侧时靠下面的 through_all 兜底（盲切到包围盒最大尺寸）。
        if cond == END_THROUGH_ALL_BOTH:
            combos = ((False, False), (False, True))
        elif one_way:
            # 单向优先：Sd=True 时 D2/T2 不生效，只朝法向一侧切
            combos = ((True, False), (True, True), (False, False), (False, True))
        else:
            combos = ((False, False), (True, False), (False, True), (True, True))
        for single, rev in combos:
            end2 = end1 if not single else END_BLIND
            actual_rev = bool(rev or requested_reverse)
            # 标签要打**实际**传下去的 Dir（rev or reverse），否则日志会骗人：
            # 2026-12-13 三通管单向切调 reverse=true 成功，method 却写 reverse=False。
            attempts.append(f"FeatureCut4(single={single}, end={end}, d={float(depth_mm):g}mm, reverse={actual_rev})")
            feature = _value(
                fm, "FeatureCut4",
                *_cut_args(single=single, end1=end1, end2=end2,
                           depth=depth, reverse=actual_rev, draft_deg=draft_deg),
            )
            if feature is not None:
                used_reverse = actual_rev
                used_single = bool(single)
                used_method = "cut"
                break
        if feature is None and end == "through_all":
            # through_all 全部落空时，退回盲切并把深度取到实体包围盒最大尺寸
            # （切得比实体深没有副作用，等价于"贯穿"）。真机实测：面上草图
            # 的 cut4 只能朝面法向（向外）切——Dir/Flip/负深度/mid_plane/
            # NormalCut 全试过都拿不到朝内的料；材料在内侧时（如顶面打
            # 通孔）此兜底也会落空，报下面的明确错误。
            try:
                box = part_box_mm(doc) or {}
                size = box.get("size_mm") or [0, 0, 0]
                fallback = max(size) or 10.0
            except Exception:  # noqa: BLE001
                fallback = 10.0
            attempts.append(f"FeatureCut4(single=False, end=blind, d={fallback:g}mm, through_all 兜底)")
            feature = _value(
                fm, "FeatureCut4",
                *_cut_args(single=False, end1=END_BLIND, end2=END_BLIND,
                           depth=fallback * MM, reverse=False, draft_deg=draft_deg),
            )
            used_reverse = False
            used_single = False
            used_method = "through_all_blind_fallback"
            if feature is None:
                raise SwError(
                    "COM_NULL：面上草图的切除只能朝面法向（向外）切，材料在"
                    "法向内侧时（如顶面打通孔）切不到料。对策：在材料另一侧的"
                    "面上画草图再切，或改用基准面草图；" + "；".join(attempts)
                )
    else:
        if cond == END_THROUGH_ALL_BOTH:
            end1, end2, single = END_THROUGH_ALL, END_THROUGH_ALL, False
        else:
            end1, end2, single = cond, END_BLIND, True
        attempts.append(f"FeatureExtrusion3(end={end}, d={float(depth_mm):g}mm)")
        feature = _value(
            fm, "FeatureExtrusion3",
            *_extrusion_args(single=single, end1=end1, end2=end2, depth=depth,
                             reverse=used_reverse, merge=merge, draft_deg=draft_deg),
        )
        used_single = bool(single)
        used_method = "extrude"
    if feature is None:
        try:
            hint = _cut_failure_hint(doc, cut)
        except Exception:  # noqa: BLE001
            hint = ""
        raise SwError(
            "COM_NULL：SW 没有生成特征（" + "；".join(attempts) + "）。"
            "常见原因：草图没有封闭轮廓、草图被别的特征吃掉、或选中的不是草图"
            + ("｜现场：" + hint if hint else "")
        )
    # 不再做前后树差集：`feature_names` 每次都是整棵树（含实体文件夹子特征），
    # 2026-12-10 实测一个盒子件上读一次 ~80 s，两次就把拉伸拖到 158 s。
    name = ""
    feat = None
    try:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
        if feat is not None:
            name = str(_value(feat, "Name"))
    except Exception:  # noqa: BLE001
        feat = None
    try:
        feat_type = str(_value(feat, "GetTypeName2")) if feat is not None else ""
    except Exception:  # noqa: BLE001
        feat_type = ""
    readback_rev = _read_definition_reverse(feat)
    dir_report = spatial.readback_direction(
        bool(requested_reverse), used_reverse, readback_rev, spatial_frame, "+n",
        source=("feature_definition" if readback_rev is not None else "write_arguments"))
    dir_report = spatial.apply_resolved_direction(dir_report, resolved_direction)
    out = {
        "op": "cut" if cut else "extrude",
        "name": name,
        "type": feat_type,
        "sketch": profile_name,
        "end": end,
        "depth_mm": float(depth_mm),
        "reverse": bool(reverse),
        "requestedReverse": bool(requested_reverse),
        "actualReverse": bool(used_reverse),
        "actualSingle": used_single,
        "directionMethod": used_method,
        "merge": bool(merge) and not cut,
        "oneWay": bool(one_way) and bool(cut),
        "method": attempts[-1],
        "direction": dir_report["direction"],
        "directionFlipped": dir_report["directionFlipped"],
        "directionVerified": dir_report["directionVerified"],
        "directionSource": dir_report["directionSource"],
        "readbackReverse": dir_report["readbackReverse"],
        "readbackConsistent": dir_report["readbackConsistent"],
    }
    if spatial_frame is not None:
        out["spatialFrame"] = spatial_frame
    if resolved_direction is not None:
        out["directionInput"] = direction
        out["directionResolved"] = resolved_direction
    if dir_report["directionFlipped"]:
        out["warning"] = (
            "方向回执：请求 %s，实际写入 %s（SW 兜底换向），directionFlipped=true"
            % (dir_report["direction"]["requested"]["request"],
               dir_report["direction"]["actual"]["request"]))
    if dir_report["readbackConsistent"] is False:
        out["warning"] = (
            "方向回读不一致：写入 reverse=%s，特征定义回读 reverse=%s"
            % (bool(used_reverse), bool(readback_rev)))
    return out


# 薄壁类型：IExtrudeFeatureData2.ThinWallType
#   0 单向（壁厚在草图一侧，本机实测为向外扩）
#   1 反向（壁厚翻到另一侧，向内缩）
#   2 中面（总壁厚以草图线居中，均分两侧）
#   3 双向（厚度1 朝前 + 厚度2 朝后，两段壁各按自己的厚度长）
THIN_TYPES = {
    "one_direction": 0,
    "opposite": 1,
    "mid_plane": 2,
    "two_direction": 3,
}


def _thin_args(*, depth: float, thk1: float, thk2: float, reverse: bool,
               merge: bool, cap_ends: bool, draft_deg: float) -> tuple:
    """FeatureExtrusionThin2 的 30 个位置参数（顺序照 2026-12-13 TLB 转储）。"""
    dchk1 = draft_deg != 0.0
    return (
        True, False, reverse,       # Sd, Flip, Dir（反向走 Dir，Flip 无效）
        END_BLIND, END_BLIND,       # T1, T2
        depth, 0.0,                 # D1, D2
        dchk1, False, False, False,  # Dchk1, Dchk2, Ddir1, Ddir2
        math.radians(draft_deg), 0.0,
        False, False, False, False,  # OffsetReverse1/2, TranslateSurface1/2
        merge,
        thk1, thk2,                 # Thk1, Thk2
        bool(cap_ends), False,      # EndThk（封端）, RevThinDir
        False, False, 0.0,          # CapEnds? / AddBends / BendRad（钣金用，恒关）
        True, True,                 # UseFeatScope, UseAutoSelect
        0, 0.0, False,              # T0, StartOffset, FlipStartOffset
    )


def _cut_thin_args(*, depth: float, thk1: float, thk2: float, reverse: bool,
                   cap_ends: bool, draft_deg: float) -> tuple:
    """FeatureCutThin2 的 29 个位置参数（顺序照 2026-12-13 TLB 转储）。

    与 `_thin_args` 的唯一结构差异：**没有 Merge**（拉伸 30 参、切除 29 参）。
    **Sd 必须是 True**：传 False 等于"两侧都切"，而 T2=blind 且 D2=0，
    SW 直接返回 None（2026-12-13 实测：四档全 None 就是这个原因）。
    """
    dchk1 = draft_deg != 0.0
    return (
        True, False, reverse,       # Sd(单方向), Flip, Dir
        END_BLIND, END_BLIND,       # T1, T2
        depth, 0.0,                 # D1, D2
        dchk1, False, False, False,
        math.radians(draft_deg), 0.0,
        False, False, False, False,
        thk1, thk2,                 # Thk1, Thk2
        bool(cap_ends), False,      # EndThk, RevThinDir
        False, False, 0.0,          # CapEnds / AddBends / BendRad
        True, True,
        0, 0.0, False,
    )


def extrude_thin(
    doc,
    sketch_name: str = "",
    depth_mm: float = 10.0,
    thickness_mm: float = 2.0,
    thickness2_mm: float = 0.0,
    thin_type: str = "one_direction",
    reverse: bool = False,
    merge: bool = True,
    cap_ends: bool = False,
    draft_deg: float = 0.0,
    cut: bool = False,
    direction: Any = None,
) -> dict[str, Any]:
    """薄壁拉伸 / 薄壁切除：按给定壁厚长成壳，或沿轮廓切出一圈等宽槽。

    cut=False 走 `FeatureExtrusionThin2`（30 参），cut=True 走
    `FeatureCutThin2`（29 参，无 Merge，Sd 必须 True）。
    两者都先建一件单向的，再统一走
    GetDefinition → ThinWallType / SetWallThickness → ModifyDefinition
    把四档类型一次性提交。**Component 必须是空 DISPATCH**（传 None 直接
    DISP_E_TYPEMISMATCH，这是 2026-12-13 之前四档全失败的真正原因）。
    """
    _require_part(doc, "薄壁拉伸")
    key = str(thin_type or "one_direction").strip().lower()
    if key not in THIN_TYPES:
        raise SwError(
            "BAD_REQUEST：thin_type 只能是 %s，收到 %r"
            % (sorted(THIN_TYPES), thin_type)
        )
    kind = THIN_TYPES[key]
    t1 = float(thickness_mm)
    t2 = float(thickness2_mm or 0.0)
    if t1 <= 0:
        raise SwError("BAD_REQUEST：薄壁厚度必须大于 0")
    if kind == 3 and t2 <= 0:
        raise SwError("BAD_REQUEST：双向薄壁需要 thickness2 > 0")
    if kind != 3:
        t2 = 0.0  # 其余三档只认一个壁厚
    depth = float(depth_mm) * MM

    profile = _pick_profile(doc, sketch_name, "薄壁切除" if cut else "薄壁拉伸")
    try:
        profile_name = str(_value(profile, "Name"))
    except Exception:  # noqa: BLE001
        profile_name = sketch_name
    spatial_frame = _profile_spatial_frame(profile)
    requested_reverse, resolved_direction = _resolve_spatial_direction(
        reverse, direction, spatial_frame, "+n")
    _clear_selection(doc)
    if not _select(profile):
        raise SwError("COM_ERROR：选不中草图 %s" % profile_name)

    if cut:
        feat = _value(
            doc.FeatureManager, "FeatureCutThin2",
            *_cut_thin_args(depth=depth, thk1=t1 * MM, thk2=t2 * MM,
                            reverse=requested_reverse, cap_ends=cap_ends,
                            draft_deg=draft_deg),
        )
    else:
        feat = _value(
            doc.FeatureManager, "FeatureExtrusionThin2",
            *_thin_args(depth=depth, thk1=t1 * MM, thk2=t2 * MM,
                        reverse=requested_reverse, merge=merge,
                        cap_ends=cap_ends, draft_deg=draft_deg),
        )
    if feat is None:
        raise SwError(
            "COM_NULL：SW 没有生成薄壁%s特征（草图 %s）。常见原因：轮廓不闭合且"
            "没封端、草图被别的特征吃掉、草图为空，或切除方向打不进材料。"
            % ("切除" if cut else "拉伸", profile_name)
        )

    applied = {"thinWallType": kind, "thickness_mm": t1, "thickness2_mm": t2}
    notes: list[str] = []
    defn = None
    try:
        defn = _value(feat, "GetDefinition")
    except Exception as exc:  # noqa: BLE001
        notes.append("GetDefinition 失败：%s" % exc)
    if defn is not None:
        try:
            _value(defn, "AccessSelections", doc, empty_dispatch())
            defn.ThinWallType = kind
            _value(defn, "SetWallThickness", True, t1 * MM)
            _value(defn, "SetWallThickness", False, t2 * MM)
            _value(feat, "ModifyDefinition", defn, doc, empty_dispatch())
        except Exception as exc:  # noqa: BLE001
            notes.append("定义改写失败：%s: %s" % (type(exc).__name__, exc))
        finally:
            try:
                _value(defn, "ReleaseSelectionAccess")
            except Exception:  # noqa: BLE001
                pass
        # 回读校验：类型/壁厚没落地就当失败，别让调用方拿着单向件当双向用。
        # SetWallThickness(False, 0) 是空操作（0=不改），非双向档 t2 回读会是
        # 默认 1.0，所以只在真的要了两侧厚度时才比 t2。
        try:
            check = _value(feat, "GetDefinition")
            got_kind = int(_value(check, "ThinWallType"))
            got_t1 = float(_value(check, "GetWallThickness", True)) / MM
            got_t2 = float(_value(check, "GetWallThickness", False)) / MM
            applied.update({"readbackType": got_kind, "readbackThk1": round(got_t1, 3),
                            "readbackThk2": round(got_t2, 3)})
            bad_thk = abs(got_t1 - t1) > 0.01 or (t2 > 0 and abs(got_t2 - t2) > 0.01)
            if got_kind != kind or bad_thk:
                raise SwError(
                    "THIN_APPLY_FAILED：薄壁定义没落地（要 type=%d thk=%g/%g，"
                    "回读 type=%d thk=%g/%g）%s"
                    % (kind, t1, t2, got_kind, got_t1, got_t2,
                       ("；" + "；".join(notes)) if notes else "")
                )
        except SwError:
            raise
        except Exception as exc:  # noqa: BLE001
            notes.append("回读失败：%s: %s" % (type(exc).__name__, exc))

    _value(doc, "EditRebuild3")
    name = ""
    try:
        last = _value(doc.Extension, "GetLastFeatureAdded")
        if last is not None:
            name = str(_value(last, "Name"))
    except Exception:  # noqa: BLE001
        pass
    try:
        feat_type = str(_value(feat, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        feat_type = ""
    readback_rev = _read_definition_reverse(feat)
    dir_report = spatial.readback_direction(
        bool(requested_reverse), bool(requested_reverse), readback_rev, spatial_frame, "+n",
        source=("feature_definition" if readback_rev is not None else "write_arguments"))
    dir_report = spatial.apply_resolved_direction(dir_report, resolved_direction)
    out = {
        "op": "cut_thin" if cut else "extrude_thin",
        "name": name,
        "type": feat_type or ("CutThin" if cut else "ExtruThin"),
        "sketch": profile_name,
        "depth_mm": float(depth_mm),
        "cut": bool(cut),
        "thin_type": key,
        "thickness_mm": t1,
        "thickness2_mm": t2,
        "cap_ends": bool(cap_ends),
        "merge": bool(merge),
        "thin": applied,
        "notes": notes,
        "reverse": bool(reverse),
        "requestedReverse": bool(requested_reverse),
        "actualReverse": bool(requested_reverse),
        "direction": dir_report["direction"],
        "directionFlipped": dir_report["directionFlipped"],
        "directionVerified": dir_report["directionVerified"],
        "directionSource": dir_report["directionSource"],
        "readbackReverse": dir_report["readbackReverse"],
        "readbackConsistent": dir_report["readbackConsistent"],
    }
    if spatial_frame is not None:
        out["spatialFrame"] = spatial_frame
    if resolved_direction is not None:
        out["directionInput"] = direction
        out["directionResolved"] = resolved_direction
    if dir_report["readbackConsistent"] is False:
        out["warning"] = (
            "方向回读不一致：写入 reverse=%s，特征定义回读 reverse=%s"
            % (bool(requested_reverse), bool(readback_rev)))
    return out


def _pick_profile(doc, sketch_name: str, what: str):
    """按名字找草图特征；名字空时取树里最后一张草图。找不到就报清楚。"""
    profile = find_feature(doc, sketch_name) if sketch_name else None
    if profile is None and not sketch_name:
        sketches = [feat for _n, kind, feat in tree_items(doc) if kind == "ProfileFeature"]
        if sketches:
            profile = sketches[-1]
    if profile is None:
        raise SwError(f"NO_ACTIVE_DOC：找不到{what}用的草图 {sketch_name!r}")
    return profile


def _sketch_seg_point2_mm(seg, getter: str) -> list[float] | None:
    """读草图段的 2D 点（米→mm）；点/元组都兼容，读不到返回 None。"""
    try:
        val = _value(seg, getter)
    except Exception:  # noqa: BLE001
        return None
    if val is None:
        return None
    try:
        if isinstance(val, (tuple, list)) and len(val) >= 2:
            return [float(val[0]) * 1000.0, float(val[1]) * 1000.0]
        for ax, ay in (("X", "Y"), ("x", "y")):
            try:
                return [float(getattr(val, ax)) * 1000.0, float(getattr(val, ay)) * 1000.0]
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        return None
    return None


def _sketch_profile_segments_mm(profile_feature) -> dict[str, Any] | None:
    """T30：把草图段读成局部 2D mm 列表，分离中心线（构造线）与轮廓段。"""
    if profile_feature is None:
        return None
    try:
        sk = _value(profile_feature, "GetSpecificFeature2")
        segs = _value(sk, "GetSketchSegments") or []
    except Exception:  # noqa: BLE001
        return None
    centerlines: list[dict[str, Any]] = []
    profile: list[dict[str, Any]] = []
    for seg in segs:
        try:
            is_construction = bool(_value(seg, "ConstructionGeometry"))
        except Exception:  # noqa: BLE001
            is_construction = False
        item: dict[str, Any] = {
            "from": _sketch_seg_point2_mm(seg, "GetStartPoint2"),
            "to": _sketch_seg_point2_mm(seg, "GetEndPoint2"),
        }
        center = _sketch_seg_point2_mm(seg, "GetCenterPoint2")
        if center is not None:
            item["center"] = center
        try:
            length_mm = float(_value(seg, "GetLength")) * 1000.0
            if math.isfinite(length_mm) and length_mm > 0:
                item["lengthMm"] = length_mm
        except Exception:  # noqa: BLE001
            pass
        (centerlines if is_construction else profile).append(item)
    return {"centerlines": centerlines, "profile": profile}


def _precheck_revolve_sketch(profile_feature) -> dict[str, Any]:
    data = _sketch_profile_segments_mm(profile_feature)
    if data is None:
        return {
            "schema": spatial.SCHEMA, "ok": True, "available": False,
            "axisCount": 0, "errors": [],
            "warnings": ["草图段不可读，跳过旋转轮廓侧别预检"],
        }
    try:
        return spatial.precheck_revolve(data.get("profile") or [], data.get("centerlines") or [])
    except Exception as exc:  # noqa: BLE001
        return {
            "schema": spatial.SCHEMA, "ok": True, "available": False,
            "axisCount": 0, "errors": [],
            "warnings": ["旋转轮廓预检异常，已放行由 SW 校验：%s: %s" % (type(exc).__name__, exc)],
        }


def _sketch_centerlines(profile_feature) -> list:
    """草图里的构造几何段（中心线）。取不到就回空表，绝不抛——它是"补轴"用的旁证。"""
    try:
        sk = _value(profile_feature, "GetSpecificFeature2")
        segs = _value(sk, "GetSketchSegments") or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for seg in segs:
        try:
            if bool(_value(seg, "ConstructionGeometry")):
                out.append(seg)
        except Exception:  # noqa: BLE001
            continue
    return out


def _centerline_brief(segs, limit: int = 4) -> str:
    """中心线端点摘要（mm），给报错文案用：轴偏到哪一眼能看出来。"""
    parts = []
    for seg in list(segs)[:limit]:
        try:
            a = [round(float(v) * 1000.0, 2) for v in _value(seg, "GetStartPoint2")]
            b = [round(float(v) * 1000.0, 2) for v in _value(seg, "GetEndPoint2")]
            parts.append("%s→%s" % (a, b))
        except Exception:  # noqa: BLE001
            parts.append("?")
    return "；".join(parts)


def revolve(
    doc,
    sketch_name: str = "",
    angle_deg: float = 360.0,
    flip: bool = False,
    cut: bool = False,
    merge: bool = True,
    thin: bool = False,
    thickness_mm: float = 0.0,
    thickness2_mm: float = 0.0,
    thin_type: str = "one_direction",
) -> dict[str, Any]:
    """草图绕中心线旋转成实体（不是曲面）。

    参数形状照 `pan-318-dsh-solidworks/driver/Program.cs:1948` 的 FeatureRevolve2，
    20 个位置参数依次是：
      SingleDir, IsSolid, IsThin, IsCut, ReverseDir, BothDirectionUpToSameEntity,
      Dir1Type, Dir2Type, Dir1Angle(弧度), Dir2Angle,
      OffsetReverse1, OffsetReverse2, OffsetDistance1, OffsetDistance2,
      ThinType, ThinThickness1, ThinThickness2,
      Merge, UseFeatScope, UseAutoSelect
    草图里必须有中心线，且闭合轮廓在中心线一侧；否则返回空。

    thin=True 时轮廓可以是**开口**的，按壁厚转出一层壳（ThinType 与拉伸同一套
    THIN_TYPES 枚举：0 单向外扩 / 1 反向 / 2 中面 / 3 双向）。
    """
    _require_part(doc, "旋转")
    angle = float(angle_deg)
    if not (0.0 < angle <= 360.0):
        raise SwError("BAD_REQUEST：旋转角度必须在 (0, 360] 度之间")
    profile = _pick_profile(doc, sketch_name, "旋转")
    try:
        profile_name = str(_value(profile, "Name"))
    except Exception:  # noqa: BLE001
        profile_name = sketch_name
    spatial_frame = _profile_spatial_frame(profile)
    revolve_precheck = _precheck_revolve_sketch(profile)
    if revolve_precheck and not revolve_precheck.get("ok", True):
        raise SwError(
            "REVOLVE_PRECHECK_FAILED：旋转轮廓未通过写前预检（草图 %s）：%s"
            % (profile_name, "；".join(revolve_precheck.get("errors") or ["轮廓侧别不成立"]))
        )
    fm = doc.FeatureManager
    thin_key = ""
    t1 = float(thickness_mm or 0.0)
    t2 = float(thickness2_mm or 0.0)
    thin_kind = 0
    if thin:
        thin_key = str(thin_type or "one_direction").strip().lower()
        if thin_key not in THIN_TYPES:
            raise SwError("BAD_REQUEST：thin_type 只能是 %s，收到 %r"
                          % (sorted(THIN_TYPES), thin_type))
        thin_kind = THIN_TYPES[thin_key]
        if t1 <= 0:
            raise SwError("BAD_REQUEST：薄壁旋转需要 thickness > 0")
        if thin_kind == 3 and t2 <= 0:
            raise SwError("BAD_REQUEST：双向薄壁旋转需要 thickness2 > 0")
        if thin_kind != 3:
            t2 = 0.0
    attempts: list[str] = []
    feature = None
    used_rev = bool(flip)
    used_axis = False
    used_plan_index = -1
    # 2026-12-21 消融（probe_revolve_axis.py，偏心中心线 y=10 不过原点 + 一侧矩形）：
    #   只选草图 mark0、草图mark0+中心线、草图mark4+中心线、只选草图+reverse、
    #   中心线先选+草图后选 —— 五种配方**全部成功**，体积都精确 18849.56 mm³。
    #   所以"偏心中心线"本身不是 REVOLVE_FAILED 的充分原因（F4 的真因未复现）。
    # 但仍按"先最小、再补轴、最后反向"的顺序试：不替换已被验证的路径，
    # 只在它失败时才把草图里的中心线显式选成回转轴（多中心线/轴是模型边时更确定）。
    plans: list[tuple[bool, bool]] = [(bool(flip), False),
                                      (bool(flip), True)]
    if angle >= 360.0:
        plans.append((not bool(flip), False))
        plans.append((not bool(flip), True))
    elif not bool(flip):
        plans.extend([(True, False), (True, True)])
    centerlines = _sketch_centerlines(profile)
    for plan_index, (rev, use_axis) in enumerate(plans):
        _clear_selection(doc)
        if not _select(profile):
            raise SwError("COM_ERROR：选不中草图 %s" % profile_name)
        axis_sel = False
        if use_axis:
            if not centerlines:
                continue
            try:
                axis_sel = bool(centerlines[0].Select4(True, empty_dispatch()))
            except Exception:  # noqa: BLE001
                axis_sel = False
            if not axis_sel:
                continue
        args = (
            True,            # SingleDir
            True,            # IsSolid（要实体，不是曲面）
            bool(thin),      # IsThin
            bool(cut),       # IsCut
            rev,             # ReverseDir
            False,           # BothDirectionUpToSameEntity
            0,               # Dir1Type: blind
            0,               # Dir2Type
            math.radians(angle),
            0.0,
            False, False,
            0.0, 0.0,
            thin_kind, t1 * MM, t2 * MM,   # ThinType + 两个薄壁厚度（m）
            bool(merge), True, True,
        )
        attempts.append("FeatureRevolve2(angle=%g°, reverse=%s, axis=%s%s)"
                        % (angle, rev, ("显式中心线" if axis_sel else "自动"),
                           ", thin=%s/%g" % (thin_key, t1) if thin else ""))
        feature = _value(fm, "FeatureRevolve2", *args)
        if feature is not None:
            used_rev = bool(rev)
            used_axis = bool(axis_sel)
            used_plan_index = plan_index
            break
    if feature is None:
        raise SwError(
            "REVOLVE_FAILED：SolidWorks 没能旋转草图 %s（试过 %d 个配方）。"
            "草图里找到 %d 条中心线%s；闭合轮廓要在轴的一侧、不能跨轴，轮廓不能自交。"
            % (profile_name, len(attempts), len(centerlines),
               ("（%s）" % _centerline_brief(centerlines)) if centerlines else "")
        )
    try:
        fname = str(_value(feature, "Name"))
    except Exception:  # noqa: BLE001
        fname = ""
    readback_rev = _read_definition_reverse(feature)
    dir_report = spatial.readback_direction(
        bool(flip), used_rev, readback_rev, spatial_frame, "+n",
        source=("feature_definition" if readback_rev is not None else "write_arguments"))
    direction_relevant = angle < 360.0
    result = {
        "ok": True,
        "name": fname,
        "type": "revolve_thin" if thin else "revolve",
        "sketch": profile_name,
        "angle_deg": angle,
        "attempts": attempts,
        "newFeatures": [fname] if fname else [],
        "message": "旋转 %s°：%s" % (angle, fname or "(未命名特征)"),
        "flip": bool(flip),
        "actualFlip": bool(used_rev),
        "actualAxis": "explicit_centerline" if used_axis else "auto",
        "directionPlanIndex": used_plan_index,
        "directionRelevant": direction_relevant,
        "direction": dir_report["direction"],
        "directionFlipped": dir_report["directionFlipped"],
        "directionVerified": dir_report["directionVerified"],
        "directionSource": dir_report["directionSource"],
        "readbackReverse": dir_report["readbackReverse"],
        "readbackConsistent": dir_report["readbackConsistent"],
    }
    if spatial_frame is not None:
        result["spatialFrame"] = spatial_frame
    result["revolvePrecheck"] = revolve_precheck
    if result["directionFlipped"] and direction_relevant:
        result["warning"] = (
            "方向回执：请求 flip=%s，实际写入 reverse=%s（SW 兜底换向），"
            "directionFlipped=true" % (bool(flip), bool(used_rev)))
    if dir_report["readbackConsistent"] is False:
        result["warning"] = (
            "方向回读不一致：写入 reverse=%s，特征定义回读 reverse=%s"
            % (bool(used_rev), bool(readback_rev)))
    if thin:
        result.update({"thin": True, "thin_type": thin_key,
                       "thickness_mm": t1, "thickness2_mm": t2})
    return result


def _sketch_frames(feat) -> list[dict[str, Any]]:
    """读草图所在平面的法向/原点：`ISketch.ModelToSketchTransform.ArrayData`。

    `ProfileFeature.GetSpecificFeature2` 直接给 ISketch，读
    `ModelToSketchTransform` **不需要进草图**（进草图那条路见
    `_active_sketch_matrix`，代价是会改活动文档状态）。

    方向约定：`ModelToSketchTransform` 是**模型→草图**。前 9 个数是列主序 3×3
    旋转矩阵 A（草图轴在模型里的方向），后 3 个数是平移 t（米），满足
    `p_sketch = A·p_model + t`。因此草图原点（p_sketch=0）在模型里是
    `-Aᵀ·t`，模型法向是 A 的第三行（即 Aᵀ 的第三列）。

    2026-12-22 实机复核（SW2024 SP0.1）：
      * front 偏移 30、top 偏移 25、right 偏移 20 的基准面草图原点分别算出
        (0,0,30)/(0,25,0)/(20,0,0)，与 `RefPlane.Transform.ArrayData` 一致；
      * 实体上视面（y=15）上的草图算出原点 (0,15,0)、法向 (0,1,0)，与
        `GetReferenceEntity().Normal` 一致。
    旧实现额外返回“草图→模型”的解释（把 t 当原点），在偏移面/实体面草图上
    会凭空多出一个沿面法向错位的假原点，可能误匹配到另一张平行基准面
    （如 y=15 的面草图误配成上视基准面 y=0）。现在只返回真解释。
    """
    try:
        sketch = _value(feat, "GetSpecificFeature2")
        mat = _value(sketch, "ModelToSketchTransform")
        data = [float(v) for v in (_value(mat, "ArrayData") or [])]
    except Exception:  # noqa: BLE001
        return []
    if len(data) < 12:
        return []
    # 列主序 3×3：A[:,0]=(d0,d1,d2) A[:,1]=(d3,d4,d5) A[:,2]=(d6,d7,d8)
    a = [[data[0], data[3], data[6]],
         [data[1], data[4], data[7]],
         [data[2], data[5], data[8]]]
    t = [data[9] / MM, data[10] / MM, data[11] / MM]
    origin = [-sum(a[i][k] * t[i] for i in range(3)) for k in range(3)]
    normal = _unit([a[2][0], a[2][1], a[2][2]])
    return [{"n": normal, "origin_mm": origin}]


def _unit(vec: list[float]) -> list[float]:
    length = math.sqrt(sum(c * c for c in vec)) or 1.0
    return [c / length for c in vec]


def _selection_count(doc) -> int:
    """选择集里的对象数（同一实体重复选不翻倍）。读不到返回 -1。"""
    try:
        return int(_value(doc.SelectionManager, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        return -1


def _plane_by_key(items, key: str):
    """在**已读好**的树里按短键（front/top/right/前视…）或全名找基准面。

    只认 RefPlane：实体平面（`PlanarFace`）没有 `Transform`，读不到法向，
    这里不猜，交给调用方报错。短键用"名字包含"匹配，避免 plane_mode 的
    兜底默认（对不上就返回 front）把别的面当成前视。
    """
    tokens = {
        "front": ("前视", "front"), "top": ("上视", "top"), "right": ("右视", "right"),
        "前视": ("前视",), "上视": ("上视",), "右视": ("右视",),
    }.get((key or "").strip().lower()) or ((key or "").strip(),)
    for name, kind, feat in items:
        if kind != "RefPlane":
            continue
        if any(t and t.lower() in name.lower() for t in tokens if t):
            return name, feat
    return None, None


def _variant_int(value) -> int | None:
    """把 pywin32 的 byref VARIANT / 标量统一成 int；读不到返回 None。"""
    if value is None:
        return None
    try:
        raw = getattr(value, "value", value)
        if isinstance(raw, (tuple, list)):
            raw = raw[0] if raw else None
        return int(raw) if raw is not None else None
    except Exception:  # noqa: BLE001
        return None


def _sketch_reference_info(feat) -> dict[str, Any]:
    """读草图挂靠的参考实体：基准面（RefPlane）还是实体平面（PlanarFace）。

    `ISketch.GetReferenceEntity(byref LEntityType)` 的实测结果（SW2024）：
      * 基准面草图：实体是 Feature，`GetTypeName2()=="RefPlane"`，LEntityType=4；
      * 实体平面草图：实体是 Face，`Normal` 可读、没有 `GetTypeName2`，LEntityType=2；
        `ModelToSketchTransform` 仍有 16 个 double，但面部参考本身不是 RefPlane，
        没有 `IRefPlane.Transform`，所以按基准面名单匹配时不能被当成 RefPlane。
    """
    out: dict[str, Any] = {"kind": "unknown", "entityType": None, "type": "", "normal": None}
    try:
        sketch = _value(feat, "GetSpecificFeature2")
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    if sketch is None:
        return out
    entity_type = _byref_int(0)
    try:
        entity = _value(sketch, "GetReferenceEntity", entity_type)
    except Exception as exc:  # noqa: BLE001
        out["entityType"] = _variant_int(entity_type)
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["entityType"] = _variant_int(entity_type)
    if entity is None:
        return out
    try:
        out["type"] = str(_value(entity, "GetTypeName2"))
    except Exception:  # noqa: BLE001
        out["type"] = ""
    if out["type"] == "RefPlane":
        out["kind"] = "refplane"
        return out
    # 实体平面：IFace2/Normal 是属性，返回 (nx, ny, nz)
    try:
        raw = _value(entity, "Normal")
        vals = [float(v) for v in list(raw)][:3]
        if len(vals) == 3 and sum(v * v for v in vals) > 1e-12:
            out["kind"] = "planar_face"
            out["normal"] = _unit(vals)
            return out
    except Exception:  # noqa: BLE001
        pass
    # 兼容 Normal 受 COM 包装影响读不出的情况：实测实体面固定是 2
    if out["entityType"] == 2:
        out["kind"] = "planar_face"
    elif out["type"]:
        out["kind"] = "other"
    return out


def _sketch_plane_normals(feat, ref_info: dict[str, Any] | None = None) -> list[list[float]]:
    """草图平面法向候选：优先取参考面法向，再用 ModelToSketchTransform 兜底。"""
    out: list[list[float]] = []
    if ref_info and ref_info.get("normal"):
        out.append(list(ref_info["normal"]))
    for frame in _sketch_frames(feat):
        normal = frame.get("n")
        if normal and len(normal) >= 3:
            out.append([float(c) for c in normal[:3]])
    return out


def _is_top_plane_normal(normal: list[float]) -> bool:
    """是否上视方向（世界 Y 轴 ±）。前视法向 Z、右视法向 X，均不满足。"""
    return len(normal) >= 3 and abs(float(normal[1])) >= 0.999


def _feature_is_suppressed(feat) -> bool:
    try:
        return bool(_value(feat, "IsSuppressed"))
    except Exception:  # noqa: BLE001
        try:
            raw = _value(feat, "IsSuppressed2", 1, None)
            if isinstance(raw, (tuple, list)):
                return bool(raw[0]) if raw else False
            return bool(raw)
        except Exception:  # noqa: BLE001
            return False


def _loft_sketch_entries(doc) -> list[tuple[str, Any]]:
    """顶层链里未压缩的草图，保持创建顺序（loft 前置检查用）。

    只走顶层 `GetNextFeature`，不递归子特征：用于放样的轮廓/插队草图都是未消费
    的顶层草图；被特征消费的草图挂在别的特征下面，不可能是“轮廓之外最后一张”。
    这样避开 `tree_items()` 对螺旋线/实体文件夹的昂贵递归（实测 J03 3.8 s → 毫秒级）。
    """
    out: list[tuple[str, Any]] = []
    seen: set = set()
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        return out
    while feat is not None and len(seen) < 4000:
        key = _feature_key(feat)
        if key in seen:
            break
        seen.add(key)
        try:
            kind = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "ProfileFeature" and not _feature_is_suppressed(feat):
            try:
                name = str(_value(feat, "Name"))
            except Exception:  # noqa: BLE001
                name = "?"
            out.append((name, feat))
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _loft_preflight_trailing_top(sketch_entries: list[tuple[str, Any]],
                                 selected_names: list[str]) -> dict[str, Any] | None:
    """放样雷区前置检查：轮廓之外最后一张草图在上视面时 SW 会静默回 None。

    2026-12-21 R6-2 实测：轮廓（前视 + 基准面1）本身没问题，只要最后创建的是
    轮廓外一张上视面草图，`InsertProtrusionBlend2` 就回 None（选择集确实是 2 个，
    重建重试也无效）；把该草图挪到轮廓之前建即正常。这里在选对象/重建前拦下，
    避免再等 SW 失败。
    """
    if not sketch_entries or not selected_names:
        return None
    selected = set(selected_names)
    last_name, last_feat = sketch_entries[-1]
    if last_name in selected:
        return None
    ref = _sketch_reference_info(last_feat)
    top_normal = next((n for n in _sketch_plane_normals(last_feat, ref)
                       if _is_top_plane_normal(n)), None)
    if top_normal is None:
        return None
    return {"sketch": last_name,
            "normal": [round(float(c), 4) for c in top_normal],
            "referenceKind": ref.get("kind") or "unknown"}


def _loft_face_sketch_hint(sketch_feats: list[tuple[str, Any]], limit: int = 4) -> str:
    face_names = [name for name, feat in sketch_feats
                  if _sketch_reference_info(feat).get("kind") == "planar_face"]
    if not face_names:
        return ""
    shown = "、".join(face_names[:limit])
    more = "" if len(face_names) <= limit else " 等 %d 张" % len(face_names)
    return ("另发现画在实体平面上的草图：%s%s（PlanarFace 无 Transform，"
            "按面匹配只认 RefPlane，可改用 profiles 显式指定或在基准面上重画）"
            % (shown, more))


def loft(doc, profiles: list[str] | None = None,
         planes: list[str] | None = None,
         guides: list[str] | None = None,
         keep_tangency: bool | None = None,
         guide_influence: int = 0) -> dict[str, Any]:
    """两张以上草图放样成实体。参数形状照 `Program.cs:1984` 的 InsertProtrusionBlend2。

    轮廓必须闭合、且在不同平面上；同平面两张草图会失败（这是 SolidWorks 的限制，
    不是我们的）。取轮廓有三种方式，优先级 profiles > planes > 最后两张：

    * `profiles`：显式名字，顺序即放样顺序（最稳）。
    * `planes`：给基准面名单（`front`/`top`/`right` 短键或「基准面1」全名），
      按面自动找**落在该面上**的草图，顺序即放样顺序。这条是为了治
      "中间插了一张草图就把最后两张顶掉"的坑——顺序由面决定，不由树尾决定。
      判定：草图法向与面法向平行（|dot| ≥ 0.9999）且草图原点落在该面内
      （沿面法向的距离 ≤ 0.2 mm）。
    * 都不给：取树里**最后两张**草图（R6 起回包带 `pickedBy`/`candidates`，
      出错也能照名字核对）。
    """
    _require_part(doc, "放样")
    names = [str(n) for n in (profiles or []) if str(n).strip()]
    plane_keys = [str(p) for p in (planes or []) if str(p).strip()]
    guide_names = [str(g) for g in (guides or []) if str(g).strip()]
    # 2026-12-25 实测（零件15 臂放样）：
    # * 引导线选择标记用 mark=2；mark=4 会得到另一种形状，mark=0/8 等于没引导；
    #   一张整草图里塞两条引导链（草图1 整张）SW 直接回 None，要拆成每链一张草图。
    # * 有引导线时 KeepTangency 必须 True：实测 KT=False 碎成 30 个面，KT=True 得 12 面。
    # * GuideCurveInfluence：0 与 1 结果同（体积一致），2 明显变瘦，默认 0。
    if keep_tangency is None:
        keep_tangency = bool(guide_names)
    influence = int(guide_influence or 0)
    picked_by = "explicit"
    candidates: list[str] = []
    plane_matches: list[dict[str, Any]] = []
    items: list[tuple[str, str, Any]] | None = None
    sketch_feats: list[tuple[str, Any]] | None = None
    if len(names) < 2 and len(plane_keys) >= 2:
        items = tree_items(doc)
        sketch_feats = [(name, feat) for name, kind, feat in items if kind == "ProfileFeature"]
        candidates = [name for name, _feat in sketch_feats]
        if len(sketch_feats) < 2:
            raise SwError(
                "BAD_REQUEST：放样至少要两张草图（树里只有 %d 张：%s）"
                % (len(sketch_feats), ", ".join(candidates) or "无")
            )
        frames: list[tuple[str, dict[str, Any]]] = []
        for name, feat in sketch_feats:
            for frame in _sketch_frames(feat):
                frames.append((name, frame))
        if not frames:
            raise SwError(
                "LOFT_PROFILE_UNREADABLE：一张草图平面都读不到（0/%d）。"
                "按面选轮廓需要草图的 ModelToSketchTransform，请改用 profiles 显式指定。"
                % len(sketch_feats)
            )
        for key in plane_keys:
            pname, pfeat = _plane_by_key(items, key)
            if pfeat is None:
                raise SwError(
                    "LOFT_PLANE_NOT_FOUND：树里找不到基准面 %r（只支持基准面 RefPlane；"
                    "可选：%s）"
                    % (key, ", ".join(n for n, k, _f in items if k == "RefPlane") or "无")
                )
            paxes = ref_plane_axes(pfeat)
            if not paxes or paxes.get("origin_mm") is None:
                raise SwError(
                    "LOFT_PLANE_NO_AXES：读不到基准面 %r 的法向/原点" % pname
                )
            pn = paxes["n"]
            po = paxes["origin_mm"]
            best = None
            for sname, frame in frames:
                sn = frame["n"]
                dot = abs(sum(a * b for a, b in zip(sn, pn)))
                if dot < 0.9999:
                    continue
                gap = abs(sum((a - b) * c for a, b, c in zip(frame["origin_mm"], po, pn)))
                if gap > 0.2:
                    continue
                if best is None or gap < best["gapMm"]:
                    best = {"plane": pname, "sketch": sname,
                            "normalDot": round(dot, 6), "gapMm": round(gap, 4)}
            if best is None:
                face_names = {name for name, feat in sketch_feats
                              if _sketch_reference_info(feat).get("kind") == "planar_face"}
                face_hits: list[tuple[str, float]] = []
                for sname, frame in frames:
                    if sname not in face_names:
                        continue
                    sn = frame["n"]
                    dot = abs(sum(a * b for a, b in zip(sn, pn)))
                    if dot < 0.9999:
                        continue
                    gap = abs(sum((a - b) * c for a, b, c in zip(frame["origin_mm"], po, pn)))
                    face_hits.append((sname, gap))
                if face_hits:
                    face_hits.sort(key=lambda hit: hit[1])
                    fname, fgap = face_hits[0]
                    raise SwError(
                        "LOFT_PROFILE_ON_FACE_UNSUPPORTED：基准面 %r（法向 %s）上没有可匹配的"
                        "基准面草图；草图 %r 落在实体平面上（PlanarFace 无 Transform），"
                        "与请求基准面法向一致但偏移 %.4f mm，planes 按 RefPlane 名单匹配不到它。"
                        "修复：改用 profiles 显式指定该实体面草图（放样本身支持实体面草图），"
                        "或在该位置新建/复用重合基准面后再按面选。"
                        % (pname, [round(c, 4) for c in pn], fname, fgap)
                    )
                face_hint = _loft_face_sketch_hint(sketch_feats)
                raise SwError(
                    "LOFT_PROFILE_NOT_ON_PLANE：%r（法向 %s）上没有草图。树里草图：%s%s"
                    % (pname, [round(c, 4) for c in pn], ", ".join(candidates),
                       ("；" + face_hint) if face_hint else "")
                )
            plane_matches.append(best)
        names = [m["sketch"] for m in plane_matches]
        if len(set(names)) < len(names):
            raise SwError(
                "LOFT_PROFILE_DUPLICATE：按面选出的草图有重复（%s），两张轮廓不能在同一张草图/同一平面上"
                % " → ".join(names)
            )
        picked_by = "plane-match"
    if len(names) < 2:
        if sketch_feats is None:
            sketch_feats = [(name, feat) for name, kind, feat in tree_items(doc)
                            if kind == "ProfileFeature"]
        candidates = [name for name, _feat in sketch_feats]
        if len(candidates) < 2:
            raise SwError(
                "BAD_REQUEST：放样至少要两张草图（树里只有 %d 张：%s；或显式传 profiles）"
                % (len(candidates), ", ".join(candidates) or "无")
            )
        names = candidates[-2:]
        picked_by = "tail-of-tree"
    # Q5 前置检查：轮廓之外最后一张草图在上视面时，SW 会静默回 None（连选择集都正常）。
    # 在清选择/放样/重建之前拦下，直接给可读错误码与修复指引。
    # 只扫顶层链（毫秒级），不为此再跑一次昂贵的 tree_items。
    sketch_entries = _loft_sketch_entries(doc)
    trail = _loft_preflight_trailing_top(sketch_entries, names)
    if trail is not None:
        raise SwError(
            "LOFT_TRAILING_TOP_SKETCH：轮廓之外最后一张草图 %r 落在上视面"
            "（法向 %s，参考类型 %s）。SolidWorks 放样在这种情况下会静默返回空结果"
            "（即使选择集点数正常、重建重试也不行）。"
            "修复：把 %r 挪到轮廓草图之前建，或改画在前视/右视/其他基准面；"
            "只传 profiles 也绕不过这个雷区。本次未选择对象、未重建。"
            % (trail["sketch"], trail["normal"], trail["referenceKind"], trail["sketch"])
        )
    # 同 sweep：不再做前后树差集（读一次树可能几十秒），成功后直接问最后特征。
    _clear_selection(doc)
    # 带引导线时轮廓要打 mark=1（2026-12-25 实测：轮廓 mark=0 + 引导 mark=2 回 None，
    # 轮廓 mark=1 + 引导 mark=2 成功；无引导时保持原来的 mark=0 不动）。
    pmark = 1 if guide_names else 0
    for index, name in enumerate(names):
        if not select_by_id2(doc, name, "SKETCH", append=index > 0, mark=pmark):
            raise SwError("SELECT_FAILED：选不中放样轮廓 %s" % name)
    for gname in guide_names:
        if not select_by_id2(doc, gname, "SKETCH", append=True, mark=2):
            raise SwError("SELECT_FAILED：选不中放样引导线 %s" % gname)
    expected_sel = len(names) + len(guide_names)
    # 选择集点数校验（2026-12-21 实测的坑）：草图刚建完就放样时，SW 会把
    # "最近创建的草图"一起算进选择集——回包里明明只有 2 个轮廓名字，
    # InsertProtrusionBlend2 照样回 None，看着像"轮廓不合格"，其实是多选了。
    # 实测：最后建的是**上视**上的草图时必炸（前视/右视上的多一张不炸）。
    # 这里把选择集压到恰好 N 个再放样；压不下来就直接报出来，别再让它伪装成几何错误。
    selected = _selection_count(doc)
    if selected != expected_sel:
        _clear_selection(doc)
        for index, name in enumerate(names):
            select_by_id2(doc, name, "SKETCH", append=index > 0, mark=pmark)
        for gname in guide_names:
            select_by_id2(doc, gname, "SKETCH", append=True, mark=2)
        selected = _selection_count(doc)
        if selected != expected_sel:
            _clear_selection(doc)
            raise SwError(
                "SELECT_FAILED：放样选择集里有 %d 个对象（应 %d 个：轮廓 %s%s）。"
                "通常是刚建完一张别的草图、它还挂在选择集里——先选中别的对象再放样，"
                "或把那张草图画在轮廓之前。"
                % (selected, expected_sel, ", ".join(names),
                   ("；引导线 " + ", ".join(guide_names)) if guide_names else "")
            )
    fm = doc.FeatureManager
    feature = _value(
        fm, "InsertProtrusionBlend2",
        False, bool(keep_tangency), False, 1, 0, 0, 0, 0,
        False, False, False, 0, 0, 0,
        True, True, True, influence,
    )
    rebuilt = False
    if feature is None:
        # 兜底一次：重建后重选再放样。注意：上视面草图雷区已在前置检查里拦下，
        # 这里重试只处理其他偶发选择态残留（实测上视雷区重建重试无效，不能靠它兜）。
        rebuilt = True
        try:
            _value(doc, "EditRebuild3")
        except Exception:  # noqa: BLE001
            pass
        _clear_selection(doc)
        for index, name in enumerate(names):
            select_by_id2(doc, name, "SKETCH", append=index > 0, mark=pmark)
        for gname in guide_names:
            select_by_id2(doc, gname, "SKETCH", append=True, mark=2)
        feature = _value(
            fm, "InsertProtrusionBlend2",
            False, bool(keep_tangency), False, 1, 0, 0, 0, 0,
            False, False, False, 0, 0, 0,
            True, True, True, influence,
        )
    if feature is None:
        _clear_selection(doc)
        raise SwError(
            "LOFT_FAILED：SolidWorks 没能放样 %s。轮廓要闭合、在不同平面上，顺序要对。"
            "%s"
            "（本次取轮廓方式=%s，选择集 %d 个，已重建重试仍失败%s）"
            "已知雷区：轮廓之外**最后建的一张草图在上视面上**时，放样会拒——"
            "把那张草图挪到轮廓之前建，或换个方向的面（前视/右视不会触发）。"
            % (" → ".join(names),
               ("带引导线（%s）失败常见：每条引导链必须单独一张草图、两端都落在首尾轮廓上"
                "（整张草图里塞两条链 SW 回 None）；引导线可用 mark=2 选中、轮廓 mark=1。"
                % "、".join(guide_names)) if guide_names else "",
               picked_by, selected,
               "；树里全部草图：" + ", ".join(candidates) if candidates else "")
        )
    lname = str(_value(feature, "Name"))
    result: dict[str, Any] = {
        "ok": True,
        "name": lname,
        "type": "loft",
        "profiles": names,
        "guides": guide_names,
        "keepTangency": bool(keep_tangency),
        "guideCurveInfluence": influence,
        "pickedBy": picked_by,
        "candidates": candidates,
        "newFeatures": [lname],
        "message": "放样 %d 个轮廓（%s）%s" % (
            len(names), picked_by,
            ("，带引导线 " + "、".join(guide_names)) if guide_names else ""),
    }
    if rebuilt:
        result["retriedAfterRebuild"] = True
    if plane_matches:
        result["planeMatches"] = plane_matches
        result["message"] = "放样 %d 个轮廓（按面选：%s）" % (
            len(names), " → ".join("%s@%s" % (m["sketch"], m["plane"]) for m in plane_matches)
        )
    return result


SWEEP_TWIST_CONSTANT = 8  # swTwistControlConstantTwistAlongPath（与 feat_sweep_cut 同源）


def _sweep_twist_options(twist: Any = 0, twist_angle_deg: Any = 0.0) -> tuple[int, float]:
    """归一化扫掠扭转参数：布尔 True→8；有角度但未给控制档→8；拒绝非法值。"""
    if isinstance(twist, bool):
        ctrl = SWEEP_TWIST_CONSTANT if twist else 0
    else:
        try:
            ctrl = int(twist or 0)
        except (TypeError, ValueError) as exc:
            raise SwError("BAD_REQUEST：twist 必须是布尔或整数控制档（0 无扭转 / 8 沿路径恒定扭转）") from exc
    if ctrl < 0:
        raise SwError("BAD_REQUEST：twist 不能为负数（%r）" % (twist,))
    try:
        ang = float(twist_angle_deg or 0.0)
    except (TypeError, ValueError) as exc:
        raise SwError("BAD_REQUEST：twist_angle_deg 必须是数字（度）") from exc
    if not math.isfinite(ang):
        raise SwError("BAD_REQUEST：twist_angle_deg 不能是 NaN/Inf")
    if abs(ang) > 1e-12 and ctrl == 0:
        ctrl = SWEEP_TWIST_CONSTANT
    return ctrl, ang


def sweep(doc, profile: str = "", path: str = "", twist: Any = 0,
          twist_angle_deg: float = 0.0) -> dict[str, Any]:
    """轮廓沿路径扫掠成实体。参数形状照 `Program.cs:2009` 的 InsertProtrusionSwept4。

    路径可以是一条**草图**，也可以是一条**曲线特征**（螺旋线这类）。2026-12-10 实测：
    螺旋线用 `SelectByID2(name, "SKETCH")` 选不上（返回 False），换成
    `"REFERENCECURVES"` 就能选上，`InsertProtrusionSwept4` 直接出 `扫描1`（类型 `Sweep`）。
    所以这里按 SKETCH → REFERENCECURVES 顺序兜底。

    **扭转（T2，2026-12-23 SW2024 SP0.1 实测）**：必须走 `IFeatureManager.InsertProtrusionSwept4`
    的 20 参重载（`IModelDoc2` 的 11 参旧版没有 TwistAngle 位）。`twist=8` 对应
    `swTwistControlConstantTwistAlongPath`，扭转角 `twist_angle_deg` 度；`twist` 传 True 也归一化到 8，
    只给非 0 角度会自动切 8。旧 `doc.InsertProtrusionSwept4` 仅在无扭转且 FeatureManager 失败时兜底。

    **几何前提**：轮廓平面要垂直于路径起点，否则扫出来的体积不可信
    （实测非垂直摆放时 V=626.57 mm³，而按 πr²·L 应有 3997.53）。要出真弹簧/螺纹，
    还得先有一个"垂直于曲线"的基准面。
    """
    _require_part(doc, "扫掠")
    profile = str(profile or "").strip()
    path = str(path or "").strip()
    twist_ctrl, twist_deg = _sweep_twist_options(twist, twist_angle_deg)
    # 读树很贵（螺旋线在场时实测一次 100 s+），所以**只在名字没给全时读一次**，
    # 名字都给全就完全跳过；成功后的新特征名直接问 GetLastFeatureAdded，不再读树。
    if not profile or not path:
        items = tree_items(doc)
        sketches = [str(_value(feat, "Name")) for _n, kind, feat in items
                    if kind == "ProfileFeature"]
        curves = [str(_value(feat, "Name")) for _n, kind, feat in items
                  if str(kind) in ("Helix",)]
        if not profile:
            profile = sketches[-1] if sketches else ""
        if not path:
            path = curves[-1] if curves else (sketches[-2] if len(sketches) >= 2 else "")
    if not profile or not path:
        raise SwError("BAD_REQUEST：扫掠需要 profile 与 path（两张草图，或草图 + 曲线）")
    # 选之前不要读树：选完 N 个对象再读树会长时间阻塞（拔模 2026-12-10 实测 100 s+）。
    curve_like = ("螺旋线" in path) or ("helix" in path.lower())
    kinds = (("REFERENCECURVES", "SKETCH") if curve_like
             else ("SKETCH", "REFERENCECURVES"))
    before = ""
    try:
        before = str(_value(_value(doc.Extension, "GetLastFeatureAdded"), "Name") or "")
    except Exception:  # noqa: BLE001
        before = ""

    def _select_pair(pmark: int, kmark: int) -> str:
        _clear_selection(doc)
        if not select_by_id2(doc, profile, "SKETCH", append=False, mark=pmark):
            raise SwError("SELECT_FAILED：选不中扫掠轮廓 %s" % profile)
        pk = ""
        for kind in kinds:
            if select_by_id2(doc, path, kind, append=True, mark=kmark):
                pk = kind
                break
        if not pk:
            raise SwError("SELECT_FAILED：选不中扫掠路径 %s（草图与曲线都没选中）" % path)
        return pk

    def _last_sweep():
        feature = None
        try:
            feature = _value(doc.Extension, "GetLastFeatureAdded")
        except Exception:  # noqa: BLE001
            feature = None
        name = str(_value(feature, "Name") or "") if feature is not None else ""
        try:
            ftype = str(_value(feature, "GetTypeName2") or "") if feature is not None else ""
        except Exception:  # noqa: BLE001
            ftype = ""
        if name and (not before or name != before) and ftype == "Sweep":
            return feature, name, ftype
        return None, name, ftype

    feature = None
    name = ""
    ftype = ""
    path_kind = ""
    used_marks = (0, 0)
    last_error = ""
    # 20 参 FeatureManager 重载：TwistCtrlOption 第 3 位、TwistAngle(弧度) 第 16 位。
    # 选槽位优先 (1,4)，失败退回旧 (0,0)（与 feat_sweep_cut 同策略，实机两者都通）。
    for pmark, kmark in ((1, 4), (0, 0)):
        try:
            path_kind = _select_pair(pmark, kmark)
        except SwError as exc:
            last_error = str(exc)
            continue
        try:
            _value(doc.FeatureManager, "InsertProtrusionSwept4",
                   True, False, int(twist_ctrl), False, False, 0, 0,
                   False, 0.0, 0.0, 0, 0, True, True, True,
                   math.radians(float(twist_deg)), False, False, 0.0, 0)
        except Exception as exc:  # noqa: BLE001
            last_error = "%s: %s" % (type(exc).__name__, exc)
        feature, name, ftype = _last_sweep()
        if feature is not None:
            used_marks = (pmark, kmark)
            break

    # 旧版 IModelDoc2 11 参兜底只在无扭转时启用：旧签名没有 TwistAngle 位，不能假装修成功。
    used_legacy = False
    if feature is None and twist_ctrl == 0 and abs(twist_deg) <= 1e-12:
        path_kind = _select_pair(0, 0)
        try:
            _value(doc, "InsertProtrusionSwept4",
                   True, False, 0, False, False, 0, 0, False, 0, 0, 0)
        except Exception as exc:  # noqa: BLE001
            last_error = "%s: %s" % (type(exc).__name__, exc)
        feature, name, ftype = _last_sweep()
        if feature is not None:
            used_marks = (0, 0)
            used_legacy = True

    if feature is None:
        raise SwError(
            "SWEEP_FAILED：扫掠没成立（最后特征=%r/%r%s）。路径要从轮廓平面出发、"
            "且是一条连续曲线；扭转需走 20 参 FeatureManager API。"
            % (name or "", ftype or "未知", ("；" + last_error) if last_error else "")
        )

    # 回读扭转定义：请求了扭转就必须与请求一致，不一致删掉新建特征再报错（不留坏特征）。
    read_ctrl = None
    read_deg = None
    try:
        defn = _value(feature, "GetDefinition")
        if defn is not None:
            v = _value(defn, "TwistControlType")
            read_ctrl = int(v or 0) if v is not None else 0
            a = _value(defn, "GetTwistAngle")
            read_deg = math.degrees(float(a or 0.0))
    except Exception:  # noqa: BLE001
        read_ctrl = None
        read_deg = None
    if twist_ctrl != 0 or abs(twist_deg) > 1e-12:
        mismatch = (
            read_ctrl is None or read_deg is None
            or int(read_ctrl) != int(twist_ctrl)
            or abs(float(read_deg) - float(twist_deg)) > 1e-3
        )
        if mismatch:
            rollback(doc, [name])
            raise SwError(
                "SWEEP_FAILED：扭转参数回读不一致，已删除新建特征 %s"
                "（请求 TwistControlType=%s / %.4f°，回读 %r / %r°）"
                % (name, twist_ctrl, twist_deg,
                   read_ctrl, round(read_deg, 4) if read_deg is not None else None)
            )

    message = "扫掠 %s 沿 %s（%s）" % (profile, path, path_kind)
    if abs(twist_deg) > 1e-12:
        message += "，扭转 %.4g°" % twist_deg
    out: dict[str, Any] = {
        "ok": True,
        "name": name,
        "type": "sweep",
        "featureType": ftype,
        "profile": profile,
        "path": path,
        "pathKind": path_kind,
        "selectionMarks": {"profile": used_marks[0], "path": used_marks[1]},
        "twist": int(twist_ctrl),
        "twistAngleDeg": float(twist_deg),
        "twistAngleRad": math.radians(float(twist_deg)),
        "options": {
            "twist": int(twist_ctrl),
            "twistAngleDeg": float(twist_deg),
            "legacyApi": bool(used_legacy),
        },
        "newFeatures": [name],
        "message": message,
    }
    if read_ctrl is not None and read_deg is not None:
        out["twistReadback"] = {
            "twistControlType": int(read_ctrl),
            "twistAngleDeg": round(float(read_deg), 6),
        }
    return out


def _sweep_candidates(doc, limit: int = 5) -> dict[str, list[str]]:
    """扫掠失败时给候选（R4，2026-12-20）。

    流水里 15 次失败（7 次最后停在 `草图8`、4 次停在 `螺旋线/涡状线1`）回的
    都是"轮廓要闭合/路径要连续"这类通则，调用方还得自己去特征树里翻名字。
    这里按类型把能当轮廓的草图、能当路径的草图/曲线各列最多 limit 个。

    同名副本 `草图1<2>` 与 `草图1` 只留一个（SW 里 `<n>` 是实例后缀，
    列全了只会让清单变成噪声）。
    """
    sketches: list[str] = []
    curves: list[str] = []
    seen: set[str] = set()

    def _add(bucket: list[str], name: str) -> None:
        base = name.split("<")[0].strip().lower()
        if not base or base in seen:
            return
        seen.add(base)
        bucket.append(name)

    try:
        for item in list_features(doc):
            name = str(item.get("name") or "")
            typ = str(item.get("type") or "")
            if not name:
                continue
            if typ == "ProfileFeature" or typ.startswith("Sketch"):
                _add(sketches, name)
            elif ("Curve" in typ) or ("Helix" in typ) or ("曲线" in name):
                _add(curves, name)
    except Exception as exc:  # noqa: BLE001
        log("扫掠候选读取失败：%s" % exc)
    return {"sketches": sketches[-limit:], "curves": curves[-limit:]}


def _sweep_candidates_note(doc) -> str:
    """候选清单拼成一句话；一个都没读到就回空串（别在错误消息里塞空括号）。"""
    try:
        cands = _sweep_candidates(doc)
    except Exception:  # noqa: BLE001
        return ""
    parts = []
    if cands.get("sketches"):
        parts.append("草图 %s" % "、".join(cands["sketches"]))
    if cands.get("curves"):
        parts.append("曲线 %s" % "、".join(cands["curves"]))
    if not parts:
        return ""
    return "当前件里可用的候选：" + "；".join(parts) + "。"


def sweep_cut(doc, profile: str = "", path: str = "", thin: bool = False,
              thickness_mm: float = 0.0, thickness2_mm: float = 0.0,
              thin_type: int = 0, profile_type: str = "sketch",
              circular_diameter_mm: float = 0.0, guides: list[str] | None = None,
              merge_smooth: bool = False, start_matching: int = 0, end_matching: int = 0,
              twist: int = 0, twist_angle_deg: float = 0.0, keep_tangency: bool = False,
              advanced_smoothing: bool = False, alignment: bool = False,
              path_align: int = 0, propagate: bool = True,
              feat_scope: bool = True, auto_select: bool = True,
              direction: int = 0) -> dict[str, Any]:
    """轮廓沿路径**扫掠切除**（扫掠刀体），扫掠的减料版本。

    参数是照着 SW「切除-扫描」属性面板一项项对齐的：

    | 面板 | 参数 | 落到的 API 位 |
    |---|---|---|
    | 轮廓：草图轮廓 | `profile`（草图名） | 选择集 |
    | 轮廓：圆形轮廓 | `profile_type="circular"` + `circular_diameter_mm` | CircularProfile / CircularProfileDiameter |
    | 轮廓：实体轮廓 | `profile`（实体名）+ `profile_type="solid"` | 选择集（SOLIDBODY） |
    | 路径 | `path` | 选择集 |
    | 引导线 | `guides=[...]`（mark=4） | 选择集 |
    | 合并平滑的面 | `merge_smooth` | BMergeSmoothFaces |
    | 起始/结束处相切类型 | `start_matching` / `end_matching`（0 无 / 1 相切 / 2 垂直） | Start/EndMatchingType |
    | 薄壁特征 | `thin` + `thickness_mm` / `thickness2_mm` / `thin_type` | IsThinBody / Thickness1/2 / ThinType |
    | 扭转控制 | `twist` + `twist_angle_deg` | TwistCtrlOption / TwistAngle(弧度) |
    | 保持相切 / 高级平滑 / 与结束端面对齐 | `keep_tangency` / `advanced_smoothing` / `alignment` | 同名位 |

    API 是 `IFeatureManager::InsertCutSwept5`（22 参，2024 tlb 实读；`InsertSweptCut`
    这个名字不存在，且方法在 IFeatureManager 上，`doc.InsertCutSwept5` 报 AttributeError）。

    判成功两道关：① 调用前后 `GetLastFeatureAdded` 名字必须变（失败时它回上一特征，
    单看类型名会假阳性）；② 前后体积差必须 > 0（刀体没碰到材料就是空切）。
    """
    _require_part(doc, "扫掠切除")
    twist_ctrl, twist_deg = _sweep_twist_options(twist, twist_angle_deg)
    profile = str(profile or "").strip()
    path = str(path or "").strip()
    kind_p = str(profile_type or "sketch").strip().lower()
    circular = kind_p in ("circular", "circle", "圆形", "圆形轮廓")
    if circular:
        if float(circular_diameter_mm or 0.0) <= 0.0:
            raise SwError("BAD_REQUEST：圆形轮廓要同时给 circular_diameter_mm")
    elif not profile:
        raise SwError("BAD_REQUEST：扫掠切除需要 profile（草图名或实体名）")
    if not path:
        raise SwError("BAD_REQUEST：扫掠切除需要 path（草图或曲线特征）")
    # ── R4 前置校验（2026-12-20）：已知注定失败的组合在动 COM 之前就拒 ─────────
    # 实体轮廓这一档在本机 SW2024 SP0.1 上 100% 静默失败（2026-12-15 实测：选择集
    # mark 0/1/4、BODYFEATURE、UseFeatScope/UseAutoSelect 四种组合、螺旋与草图路径
    # 全试过，一律不建特征、体积不变）。原来要跑完整轮两套 mark 才在末尾报同一句，
    # 现在直接在这里回，省掉整轮 COM（含两次选择 + 两次InsertCutSwept5）。
    if kind_p in ("solid", "body", "实体", "实体轮廓"):
        raise SwError(
            "SWEEP_CUT_NO_SOLID_PROFILE：实体轮廓这一档在本机 SW2024 SP0.1 上"
            "InsertCutSwept5 静默失败（SW 侧不认 body 当轮廓，实测选择本身是对的）。"
            "改用草图轮廓（profile_type=sketch）或圆形轮廓（circular）——"
            "把实体截面的边用「转换实体引用」投影到一张草图里，再用那张草图当轮廓。")
    try:
        vol_before = float(mass_properties(doc).get("volume_mm3") or 0.0)
    except Exception:  # noqa: BLE001
        vol_before = 0.0
    before = ""
    try:
        before = str(_value(_value(doc.Extension, "GetLastFeatureAdded"), "Name") or "")
    except Exception:  # noqa: BLE001
        before = ""
    args22 = (bool(propagate), bool(alignment), int(twist_ctrl),
              bool(keep_tangency), bool(advanced_smoothing),
              int(start_matching), int(end_matching),
              bool(thin), float(thickness_mm) * MM, float(thickness2_mm) * MM, int(thin_type),
              int(path_align), bool(feat_scope), bool(auto_select),
              math.radians(float(twist_deg)), bool(merge_smooth),
              False, False, False,
              bool(circular), float(circular_diameter_mm) * MM, int(direction))

    # ── 选择槽位 mark（2026-12-16 实测，重建滚花螺母时抓到）────────────────────
    # 轮廓 mark=1、路径 mark=4 是 SW 认的"分槽"选择：右视基准面上的路径草图（不过轮廓）
    # 只有这组 mark 能建出 SweepCut（实测 mark(1,4) 成，其余 8 组全失败）；
    # 旧代码 profile/path 都 mark=0，靠几何自动归类 —— 路径正好穿过轮廓尖点时能成
    # （v8 的前视面路径），路径不过轮廓时 InsertCutSwept5 一律失败
    # （不建特征，GetLastFeatureAdded 还停在草图）。旧写法 (0,0) 留作兜底。
    curve_like = ("螺旋线" in path) or ("helix" in path.lower())
    # 2026-12-16 加 REFCURVE：投影曲线特征（曲线1 / RefCurve）只有 SelectByID2(名,"REFCURVE")
    # 能选中（REFERENCECURVES/SKETCH 都 False）。
    kinds = (("REFERENCECURVES", "REFCURVE", "SKETCH") if curve_like
             else ("SKETCH", "REFERENCECURVES", "REFCURVE"))

    def _select_for_sweep(pmark, kmark, gmark):
        _clear_selection(doc)
        if not circular:
            if kind_p in ("solid", "body", "实体", "实体轮廓"):
                if not select_by_id2(doc, profile, "SOLIDBODY", append=False, mark=pmark):
                    raise SwError("SELECT_FAILED：选不中扫掠切除的实体轮廓 %s" % profile)
            elif not select_by_id2(doc, profile, "SKETCH", append=False, mark=pmark):
                raise SwError("SELECT_FAILED：选不中扫掠切除的轮廓 %s" % profile)
        pk = ""
        for kind in kinds:
            if select_by_id2(doc, path, kind, append=True, mark=kmark):
                pk = kind
                break
        if not pk:
            raise SwError("SELECT_FAILED：选不中扫掠切除的路径 %s" % path)
        pg: list[str] = []
        for g in (guides or []):
            gname = str(g or "").strip()
            if not gname:
                continue
            okg = select_by_id2(doc, gname, "REFERENCECURVES", append=True, mark=gmark) \
                or select_by_id2(doc, gname, "SKETCH", append=True, mark=gmark)
            if okg:
                pg.append(gname)
        return pk, pg

    feature = None
    name = ""
    kind_name = ""
    path_kind = ""
    picked_guides: list[str] = []
    used_marks = (1, 4)
    for pmark, kmark, gmark in ((1, 4, 8), (0, 0, 4)):
        path_kind, picked_guides = _select_for_sweep(pmark, kmark, gmark)
        # InsertCutSwept5 在 **IFeatureManager** 上（IModelDoc2 的 dispatch 里没有这一支，
        # 直接 doc.InsertCutSwept5 报 AttributeError）。先走 FeatureManager，再退回 doc。
        ok = False
        try:
            _value(doc.FeatureManager, "InsertCutSwept5", *args22)
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            try:
                _value(doc, "InsertCutSwept5", *args22)
            except Exception:  # noqa: BLE001
                pass
        feature = None
        try:
            feature = _value(doc.Extension, "GetLastFeatureAdded")
        except Exception:  # noqa: BLE001
            feature = None
        name = str(_value(feature, "Name") or "")
        try:
            kind_name = str(_value(feature, "GetTypeName2") or "")
        except Exception:  # noqa: BLE001
            kind_name = ""
        used_marks = (pmark, kmark)
        if name and (not before or name != before) and kind_name not in ("", "RefPlane", "ProfileFeature"):
            break  # 成了：这个 mark 槽位作数
    if not name or (before and name == before) or kind_name in ("", "RefPlane", "ProfileFeature"):
        # solid 那一档已在函数开头前置拒绝（R4），这里只剩草图/圆形轮廓两条路。
        # R4：附带候选清单，别让人再去特征树里翻名字。
        # 读树前先清选择集：选完草图/曲线后直接读特征树会阻塞（feat_helix 踩过）。
        try:
            _clear_selection(doc)
        except Exception:  # noqa: BLE001
            pass
        raise SwError(
            "SWEEP_CUT_FAILED：扫掠切除没成立（最后特征=%r/%r）。轮廓要闭合、"
            "轮廓平面要垂直于路径起点、路径要连续。常见三因：① 轮廓草图没闭合"
            "（有缺口/多段没接上）；② 轮廓草图不在路径起点、或所在平面与路径起点不垂直；"
            "③ 路径自身断开（分段草图/曲线有缝），或路径穿过轮廓内部导致自相交。%s"
            % (name, kind_name, _sweep_candidates_note(doc)))
    removed = 0.0
    try:
        vol_after = float(mass_properties(doc).get("volume_mm3") or 0.0)
        removed = vol_before - vol_after
    except Exception:  # noqa: BLE001
        removed = 0.0
    if vol_before and removed <= 1e-6:
        raise SwError(
            "SWEEP_CUT_EMPTY：特征建出来了但一点料都没切掉（%s）。刀体没碰到实体——"
            "检查轮廓是否落在材料外侧、路径是否穿过实体。" % name)
    return {
        "ok": True,
        "name": name,
        "type": "sweep_cut",
        "featureType": kind_name,
        "profile": profile or ("圆形 Ø%s" % circular_diameter_mm),
        "profileType": ("circular" if circular else kind_p),
        "path": path,
        "pathKind": path_kind,
        "guides": picked_guides,
        "selectionMarks": {"profile": used_marks[0], "path": used_marks[1]},
        "removed_mm3": round(removed, 3),
        "volume_mm3": round(vol_before - removed, 3) if vol_before else None,
        "options": {
            "thin": bool(thin), "thicknessMm": thickness_mm,
            "thickness2Mm": thickness2_mm, "thinType": int(thin_type),
            "mergeSmooth": bool(merge_smooth), "startMatching": int(start_matching),
            "endMatching": int(end_matching), "twist": int(twist_ctrl),
            "twistAngleDeg": float(twist_deg), "keepTangency": bool(keep_tangency),
            "advancedSmoothing": bool(advanced_smoothing), "alignment": bool(alignment),
        },
        "newFeatures": [name],
        "message": "扫掠切除 %s 沿 %s（%s），切掉 %.3f mm³"
                   % (profile or "圆形轮廓", path, path_kind, removed),
    }


def rollback(doc, names: list[str]) -> list[str]:
    """按名字倒序删掉本次建的特征（一步失败整步撤销的后半截）。

    **每一步都回读特征树校验**：旧实现只要 `EditDelete` 没抛异常就把名字记成"已删"，
    但草图这类对象在"没真正选中"时会弹「无任何一个所选的实体可被删除」并空跑，
    于是出现"报删未删"（2026-12-12 踩过两次：草图2 / 草图5 都留在了树里）。
    """
    removed: list[str] = []
    for name in reversed(names):
        feat = find_feature(doc, name)
        if feat is None:
            continue
        try:
            _clear_selection(doc)
            if not _select(feat):
                continue
            _value(doc, "EditDelete")
            _clear_selection(doc)
            if find_feature(doc, name) is None:   # 回读校验：真没了才记
                removed.append(name)
        except Exception:  # noqa: BLE001
            continue
    return removed


def build(doc, steps: list[dict[str, Any]], atomic: bool = True) -> dict[str, Any]:
    """按顺序跑 sketch / extrude（含 cut）步骤，最后回读体积与包围盒。

    atomic=True 时某一步失败会删掉本次调用已经建出来的特征，零件回到调用前。
    """
    _require_part(doc, "建模")
    if not steps:
        raise SwError("BAD_REQUEST：steps 不能为空")
    if len(steps) > 60:
        raise SwError("BAD_REQUEST：一次最多 60 步")
    created: list[dict[str, Any]] = []
    started = time.perf_counter()
    try:
        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise SwError(f"BAD_REQUEST：第 {index} 步不是对象")
            op = str(step.get("op", "")).strip().lower()
            # 卡死诊断：真挂住时从 stderr 最后一格就知道是哪一步、哪个草图。
            # stderr 不进 stdout 协议，加它没有风险。
            if op == "sketch":
                step_desc = "on=%s" % str(step.get("on", "front"))
            else:
                step_desc = "sketch=%s" % str(step.get("sketch", "") or "")
            print("sw_forge build step %d: %s %s" % (index, op, step_desc),
                  file=sys.stderr, flush=True)
            if op == "sketch":
                created.append(sketch(doc, on=str(step.get("on", "front")),
                                      entities=step.get("entities") or [],
                                      constraints=step.get("constraints") or None,
                                      dimensions=step.get("dimensions") or None,
                                      pattern=step.get("pattern") or None,
                                      rotate_deg=step.get("rotate_deg") or step.get("rotateDeg") or None))
            elif op in ("extrude", "cut"):
                if step.get("thin"):
                    created.append(extrude_thin(
                        doc,
                        sketch_name=str(step.get("sketch", "") or ""),
                        depth_mm=float(step.get("depth", 10.0)),
                        thickness_mm=float(step.get("thickness", 2.0)),
                        thickness2_mm=float(step.get("thickness2", 0.0) or 0.0),
                        thin_type=str(step.get("thin_type", "one_direction")
                                      or "one_direction"),
                        reverse=bool(step.get("reverse", False)),
                        merge=bool(step.get("merge", True)),
                        cap_ends=bool(step.get("cap_ends", False)),
                        draft_deg=float((step.get("draft") if step.get("draft") is not None else step.get("draft_deg", 0.0)) or 0.0),
                        cut=(op == "cut"),
                        direction=step.get("direction"),
                    ))
                else:
                    created.append(extrude(
                    doc,
                    sketch_name=str(step.get("sketch", "") or ""),
                    depth_mm=float(step.get("depth", 10.0)),
                    end=str(step.get("end", "blind") or "blind"),
                    cut=(op == "cut") or bool(step.get("cut", False)),
                    reverse=bool(step.get("reverse", False)),
                    merge=bool(step.get("merge", True)),
                    draft_deg=float((step.get("draft") if step.get("draft") is not None else step.get("draft_deg", 0.0)) or 0.0),
                    # one_way：cut 只朝一侧切（不加就是老的双向盲切）
                    one_way=bool(step.get("one_way", False)),
                    direction=step.get("direction"),
                ))
            elif op == "revolve":
                created.append(revolve(
                    doc,
                    sketch_name=str(step.get("sketch", "") or ""),
                    angle_deg=float(step.get("angle", 360.0)),
                    flip=bool(step.get("flip", False)),
                    cut=bool(step.get("cut", False)),
                    merge=bool(step.get("merge", True)),
                    thin=bool(step.get("thin", False)),
                    thickness_mm=float(step.get("thickness", 0.0) or 0.0),
                    thickness2_mm=float(step.get("thickness2", 0.0) or 0.0),
                    thin_type=str(step.get("thin_type", "one_direction")
                                  or "one_direction"),
                ))
            elif op == "loft":
                explicit = step.get("profiles") or []
                if not explicit and step.get("sketch"):
                    explicit = [str(step.get("sketch"))]
                created.append(loft(
                    doc,
                    profiles=list(explicit) or None,
                    planes=list(step.get("planes") or []) or None,
                    guides=list(step.get("guides") or []) or None,
                    keep_tangency=(bool(step.get("keep_tangency"))
                                   if step.get("keep_tangency") is not None else None),
                    guide_influence=int(step.get("guide_influence", 0) or 0),
                ))
            elif op == "plane":
                if step.get("curve"):
                    created.append(plane_on_curve(
                        doc,
                        curve=str(step.get("curve")),
                        point_mm=step.get("point"),
                    ))
                else:
                    created.append(ref_plane(
                        doc,
                        on=str(step.get("on", "front")),
                        distance_mm=float(step.get("distance", 50.0)),
                        flip=bool(step.get("flip", False)),
                    ))
            elif op == "sweep":
                twist_val = step.get("twist", 0)
                twist_ang = step.get(
                    "twist_angle_deg",
                    step.get("twist_angle", step.get("twist_deg", 0.0)),
                )
                created.append(sweep(
                    doc,
                    profile=str(step.get("profile") or step.get("sketch") or ""),
                    path=str(step.get("path") or ""),
                    twist=twist_val,
                    twist_angle_deg=twist_ang if twist_ang is not None else 0.0,
                ))
            else:
                raise SwError(
                    f"BAD_REQUEST：第 {index} 步的 op={op!r} 还不支持"
                    "（本版支持 sketch / plane / extrude / cut / revolve / loft / sweep）"
                )
            created[-1]["step"] = index
    except SwError as exc:
        report: dict[str, Any] = {
            "ok": False,
            "error": str(exc),
            "created": created,
            "doc": doc_title(doc),
        }
        if atomic:
            names = [c.get("name") for c in created if c.get("name")]
            report["rolled_back"] = rollback(doc, names)
        try:
            report.update(geometry_snapshot(doc))
            # R6（2026-12-21）：atomic 回滚后再读几何，体积是**回滚后**的，不是失败那一刻的。
            # 不说清楚会被当成"失败步建出来一半的体积"去对账。
            if report.get("rolled_back"):
                report["geometryNote"] = ("几何量在回滚后回读：本次已建特征 %s 已删除，"
                                          "volume 是回到调用前的值，不是失败步的中间状态"
                                          % ", ".join(report["rolled_back"]))
        except Exception:  # noqa: BLE001
            pass
        report["duration_ms"] = int((time.perf_counter() - started) * 1000)
        return report

    report = {
        "ok": True,
        "doc": doc_title(doc),
        "created": created,
        # 新特征名直接取各步回包，不再做整树差集（读一次树几十秒到几分钟）
        "newFeatures": [c.get("name") for c in created if c.get("name")],
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }
    report.update(geometry_snapshot(doc))
    return report


def rebuild_report(doc) -> dict[str, Any]:
    """重建一次并回读体积/包围盒。逐特征的错误码还没接（本机未验证）。"""
    flag = None
    try:
        flag = bool(_value(doc, "EditRebuild3"))
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：重建失败（{type(exc).__name__}: {exc}）") from exc
    report: dict[str, Any] = {
        "ok": True,
        "rebuilt": flag,
        "doc": doc_title(doc),
        "features": [{"name": n, "type": k} for n, k, _f in tree_items(doc)],
    }
    report.update(geometry_snapshot(doc))
    return report


# ---------------------------------------------------------------------------
# 2.2 草图尺寸（dimension）——真机消融结论（2026-12-08 / 2026-12-09 复核）：
#   * IModelDocExtension.AddDimension(x,y,z,dir) 返回 None 且不建尺寸；
#   * doc.AddDimension2(x,y,z)：退出草图后选择被清空 → 立即返回 None；
#     草编态直接调 → 也是 None（2026-12-09 实测，0.0s 返回）；
#   * SketchManager.AddAlongXDimension / AddAlongYDimension（索引里官方"沿轴标注"
#     接口，返回 DisplayDimension）：草编态两段已选中时**锁死 SW 主线程**，
#     不弹任何框，connect/ActiveDoc 全部无响应，只能强杀 SLDWORKS 进程；
#   * ISketch.AutoDimension（官方"自动尺寸"）：同样锁死。
#   结论：SW 2024 SP0.1 这套破解版在"无 GUI 交互"的自动化上下文里，尺寸标注
#   相关 API 会死锁，硬调一次就把 SW 弄死。所以 dimension 改为**纯只读**：
#   回读已有尺寸 + 按端点算几何间距（净间隙），可选与期望值比对。
#   真要标注尺寸，在 SW 界面手工点（人机协同），不进自动化链路。
# ---------------------------------------------------------------------------


def _watchdog_dialogs():
    """把 SW 弹出的模态错误框关掉（AddDimension2 的挂死伴随物）。

    2026-12-09 改：原来是 sw.GetUserWindowWindows() 遍历 + win.Close()，
    那是走 COM 的——SW 主线程被模态框卡住时，这条调用自己也会卡，
    直连脚本看不出来，桥子进程里就是它把看门狗一起拖死。
    现在改用 EnumWindows + PostMessage(WM_CLOSE)：纯 Win32，外部线程照样能关，
    不碰 COM、不依赖调用方的消息泵。
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WM_CLOSE = 0x0010
        targets = []

        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            cls = ctypes.create_unicode_buffer(64)
            title = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 64)
            user32.GetWindowTextW(hwnd, title, 256)
            # 只碰标准对话框（类名 #32770），标题带"错误/Error"，别误关主窗口
            if cls.value == "#32770" and ("错误" in title.value or "Error" in title.value):
                targets.append(hwnd)
            return True

        user32.EnumWindows(EnumProc(_cb), 0)
        for hwnd in targets:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    except Exception:  # noqa: BLE001
        pass


def dimension(doc, seg_a, seg_b, expect_mm=None, annotate=True,
              sketch: str | None = None) -> dict[str, Any]:
    """尺寸：AutoDimension2 基准线法自动标注 + 回读已有尺寸 + 净间距核对。

    2026-12-09 修订（第二次结论，取代"API 不可用"那条）：社区 skill
    （refs/community-plugins/solidworks-automation-skill/scripts/sw_part.py
    auto_dimension_sketch）的写法在我们机器上**验证成立**——关键是先按 Mark
    选好基准线，再调 AutoDimension2：
        垂直线 Select3(append=False, Mark=2)   # swAutodimMark_e 2=水平基准
        水平线 Select3(append=True,  Mark=4)   # 4=垂直基准
        ISketch.AutoDimension2(1, 1, -1, 1, -1)   # 全实体/Baseline/Below/Left
    实测 rv=0（0.03 s），生成 D1@草图1=40 mm。反例：不带基准线直接
    AutoDimension / AddDimension2 → 锁死主线程。所以死锁根因是"缺基准线标记"，
    不是 API 本身不可用。
    已知限制：一次调用只产出 1 个基准尺寸；第二次调用 SW 判"已完成"不新增，
    要第二个方向的尺寸得手工或在界面补。

    seg_a / seg_b：草图上两条线段的端点 [[x,y,z],[x,y,z]]（模型空间 mm），
    用来指定基准线；会给 seg_a 的竖线配 mark=2、seg_b 的横线配 mark=4，
    方向不符时自动交换，缺一条时按方向自动挑。
    expect_mm：可选，与段长或净间隙之一相符（±0.05）即 pass。
    annotate：是否真的执行 AutoDimension2 标注（默认 True）。
    """
    _require_part(doc, "读尺寸")
    entry_title = doc_title(doc)
    entry_stem = os.path.splitext(entry_title)[0]
    _activate_doc(doc, entry_title)
    for label, seg in (("seg_a", seg_a), ("seg_b", seg_b)):
        if not (isinstance(seg, (list, tuple)) and len(seg) == 2
                and all(isinstance(p, (list, tuple)) and len(p) >= 3 for p in seg)):
            raise SwError(f"BAD_REQUEST：{label} 要 [[x,y,z],[x,y,z]] 端点数组")

    sketch_name = ""
    profiles = [name for name, kind, _feat in tree_items(doc) if kind == "ProfileFeature"]
    if sketch:
        # 2026-12-10：一个零件常常有多张草图（底壳就是 草图1 主体 + 草图2 法兰），
        # 以前一律取第一张，第二张永远标不上。按名字（允许子串）挑。
        hit = [n for n in profiles if sketch == n] or [n for n in profiles if sketch in n]
        if not hit:
            raise SwError("NOT_FOUND：找不到草图「%s」，这个零件有 %s"
                          % (sketch, "、".join(profiles) or "（没有草图）"))
        sketch_name = hit[0]
    elif profiles:
        sketch_name = profiles[0]
    if not sketch_name:
        raise SwError("NO_ACTIVE_DOC：这个零件里没有草图（尺寸只能作用在草图上）")

    dims_before = _own_dims(doc, _display_dims(doc), entry_stem)

    mark = {"attempted": False, "ok": False, "return_code": None, "code": None,
            "baseline": None}
    if annotate:
        mark = _autodimension_baseline(doc, seg_a, seg_b, sketch=sketch_name)

    _activate_doc(doc, entry_title)  # 进草图/出草图会把活动文档切走，读之前拉回来
    dims = _own_dims(doc, _display_dims(doc), entry_stem)
    # 草绘尺寸不一定进显示尺寸链（2026-12-09 实测：D2@草图1 就漏在链外），
    # 补一轮 D1..D4@{草图} 探测，created 才不会少报。
    for idx in range(1, 5):
        base = "D%d@%s" % (idx, sketch_name)
        if any(str(d["name"]).rsplit("@", 1)[0] == base for d in dims):
            continue
        try:
            one = doc.Parameter(base)
        except Exception:  # noqa: BLE001
            one = None
        if one is None:
            continue
        try:
            dims.append({"name": str(one.FullName),
                         "value_mm": round(float(one.SystemValue) * 1000.0, 3)})
        except Exception:  # noqa: BLE001
            pass
    before_names = {d["name"] for d in dims_before}
    created = [d for d in dims if d["name"] not in before_names]

    # 几何量：段长 + 两条线段的净间隙（取非零的那个方向，正好就是"尺寸"的含义）
    def _pair(seg):
        p1, p2 = seg[0], seg[1]
        return (float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1]))

    a1, a2 = _pair(seg_a)
    b1, b2 = _pair(seg_b)
    a_len = round(((a2[0] - a1[0]) ** 2 + (a2[1] - a1[1]) ** 2) ** 0.5, 3)
    b_len = round(((b2[0] - b1[0]) ** 2 + (b2[1] - b1[1]) ** 2) ** 0.5, 3)

    ax_min, ax_max = sorted((a1[0], a2[0]))
    bx_min, bx_max = sorted((b1[0], b2[0]))
    ay_min, ay_max = sorted((a1[1], a2[1]))
    by_min, by_max = sorted((b1[1], b2[1]))
    x_gap = round(max(0.0, max(bx_min - ax_max, ax_min - bx_max)), 3)
    y_gap = round(max(0.0, max(by_min - ay_max, ay_min - by_max)), 3)

    measured = {
        "a_len_mm": a_len,
        "b_len_mm": b_len,
        "x_gap_mm": x_gap,
        "y_gap_mm": y_gap,
    }

    passed = None
    hit = None
    if expect_mm is not None:
        target = float(expect_mm)
        for key, val in measured.items():
            if abs(val - target) <= 0.05:
                passed, hit = True, key
                break
        if passed is None:
            passed = False

    return {
        "op": "dimension",
        "sketch": sketch_name,
        "created": created,
        "dims": dims,
        "measured": measured,
        "expect_mm": None if expect_mm is None else float(expect_mm),
        "pass": passed,
        "matched": hit,
        "mark": mark,
        "note": ("AutoDimension2 基准线法：垂直线 mark=2（水平基准）+ 水平线 mark=4"
                 "（垂直基准）→ rv=0 生成基准尺寸。一次只出 1 个尺寸；第二个方向的"
                 "尺寸需界面手工补。不要用 AddDimension2 / AddAlongX（会锁死）。"),
    }


def _doc_stem(doc) -> str:
    """零件名（不带扩展名）。FullName 的后缀是 @<零件名>.Part，用来认领尺寸。"""
    try:
        return os.path.splitext(doc_title(doc))[0]
    except Exception:  # noqa: BLE001
        return ""


def _own_dims(doc, dims: list[dict[str, Any]], stem: str | None = None) -> list[dict[str, Any]]:
    """只留属于本文档的尺寸。

    2026-12-09 实测：标注期间 SW 把活动文档切到另一个零件后，
    `GetFirstDisplayDimension` 会吐**别的零件**的尺寸（FullName 后缀写着人家名字），
    拿来算 created 就会虚报一堆"新尺寸"。后缀对不上的一律丢。
    """
    stem = stem or _doc_stem(doc)
    if not stem:
        return dims
    out = []
    for item in dims:
        name = str(item.get("name") or "")
        owner = name.rsplit("@", 1)[-1] if "@" in name else ""
        if owner.endswith(".Part") or owner.endswith(".SLDPRT"):
            if owner.split(".")[0] != stem:
                continue
        out.append(item)
    return out


def _activate_doc(doc, title: str | None = None) -> bool:
    """把目标文档推到前台：显示尺寸链只保证认活动文档。

    2026-12-09 实测坑：`ActivateDoc3` 是 (String Name, Boolean, Int32, Int32&)，
    早先按 `(doc, 0)` 传参一直是失败的（静默 False），所以"打开后激活文档"从没生效过；
    多文档并存时，进/出草图一回车，活动文档就跳回别的零件，尺寸清单跟着串味。
    这里按标题激活并回读校验，成功返回 True。
    """
    try:
        sw = connect()
        want = title or doc_title(doc)
        if not want:
            return False
        cur = _value(sw, "ActiveDoc")
        if cur is not None and doc_title(cur) == want:
            return True
        # 2026-12-13：两处老坑一次修完
        #   ① 原实现直接传 VARIANT 的 errs，gen_py 早期绑定下必抛 TypeError 被吞成 False；
        #   ② 只按标题试一次，工程图标题是「xxx - 图纸1」，ActivateDoc3 未必认。
        # 改走 focus_doc：它按"标题 → 全路径 → 文件名"三个候选各试一轮并回读校验。
        try:
            focus_doc(sw, want)
        except SwError:
            return False
        cur = active_doc_or_none(sw)
        return bool(cur is not None and (same_document(cur, doc) or doc_title(cur) == want))
    except Exception:  # noqa: BLE001
        return False


def iter_display_dimensions(feat, limit: int = 512):
    """只读遍历一个特征挂的显示尺寸（DisplayDimension）。

    2026-12-24 修：原先 `_display_dims` 按 `dd.GetNext3()` 往下走，但本机 SW2024
    的 DisplayDimension.GetNext3 是 None（属性式访问拿到空），链子在第一个尺寸后
    就断了，整份零件只回读到 1 个尺寸。遍历下一条必须用
    `IFeature.GetNextDisplayDimension(当前 DisplayDimension)`；实机在钩形草图
    上验证能完整拿到 D1..D9 共 9 个尺寸。
    """
    try:
        dd = _value(feat, "GetFirstDisplayDimension")
    except Exception:  # noqa: BLE001
        return
    guard = 0
    while dd is not None and guard < limit:
        guard += 1
        yield dd
        nxt = None
        try:
            nxt = _value(feat, "GetNextDisplayDimension", dd)
        except Exception:  # noqa: BLE001
            nxt = None
        if nxt is None:
            # 老路径兜底（部分版本/接口可能仍只暴露 GetNext3）
            try:
                nxt = _value(dd, "GetNext3")
            except Exception:  # noqa: BLE001
                nxt = None
        if nxt is None:
            break
        dd = nxt


def _display_dims(doc, limit: int = 512) -> list[dict[str, Any]]:
    """遍历特征树收集显示尺寸（名 + 值 mm）。

    2026-12-09 修：原来 limit=12，仪表盒底壳那种零件光特征尺寸就 12 个，
    新标出来的 D1@草图1 会被截在窗口外，created 判空 → 工具谎报"没有新增尺寸"。
    同时按 FullName 去重，避免同一尺寸挂多处时重复计数。
    """
    dims: list[dict[str, Any]] = []
    seen: set[str] = set()
    f = _value(doc, "FirstFeature")
    while f is not None and len(dims) < limit:
        for dd in iter_display_dimensions(f, limit=max(1, limit - len(dims))):
            if len(dims) >= limit:
                break
            try:
                dim = _value(dd, "GetDimension2", 0)
                if dim is not None:
                    name = str(dim.FullName)
                    if name and name not in seen:
                        seen.add(name)
                        dims.append({
                            "name": name,
                            "value_mm": round(float(dim.SystemValue) * 1000.0, 3),
                        })
            except Exception:  # noqa: BLE001
                pass
        try:
            f = _value(f, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return dims


def _empty_callout():
    """Select3 的 Callout 参数要 VT_DISPATCH 空值，直接传 None 会类型不匹配。"""
    try:
        import pythoncom
        from win32com.client import VARIANT

        return VARIANT(pythoncom.VT_DISPATCH, None)
    except Exception:  # noqa: BLE001
        return None


def _seg_endpoints_mm(seg) -> tuple[tuple[float, float], tuple[float, float]]:
    """取草图段两端点（mm）。GetStartPoint/GetEndPoint 返回 tuple 或点对象。"""
    sp = _value(seg, "GetStartPoint")
    ep = _value(seg, "GetEndPoint")

    def conv(p):
        if isinstance(p, (tuple, list)):
            return float(p[0]) / MM, float(p[1]) / MM
        return float(p.X) / MM, float(p.Y) / MM

    return conv(sp), conv(ep)


def _seg_is_horizontal(seg):
    try:
        s, e = _seg_endpoints_mm(seg)
    except Exception:  # noqa: BLE001
        return None
    return abs(e[0] - s[0]) >= abs(e[1] - s[1])


def _match_segment(segs, want_endpoints, tol=1e-2):
    """按端点（mm，容差 0.01）匹配草图段：两端点都要对上，端点顺序可反。"""
    want = [(float(p[0]), float(p[1])) for p in want_endpoints]
    if len(want) != 2:
        return None
    w1, w2 = want
    for seg in segs:
        try:
            s, e = _seg_endpoints_mm(seg)
        except Exception:  # noqa: BLE001
            continue

        def near(p, w):
            return abs(p[0] - w[0]) < tol and abs(p[1] - w[1]) < tol

        if (near(s, w1) and near(e, w2)) or (near(s, w2) and near(e, w1)):
            return seg
    return None


def _autodimension_baseline(doc, seg_a, seg_b, sketch: str | None = None) -> dict[str, Any]:
    """社区方案落地：选基准线（竖 mark=2 / 横 mark=4）→ ISketch.AutoDimension2。

    出处：refs/community-plugins/solidworks-automation-skill/scripts/sw_part.py
    的 auto_dimension_sketch。2026-12-09 实测 rv=0、0.03 s 生成 D1@草图1。
    不抛异常，失败用 code 说明（调用方据此回落到只读核对）。
    """
    info: dict[str, Any] = {
        "attempted": True, "ok": False, "return_code": None,
        "code": None, "baseline": None,
    }
    sm = _value(doc, "SketchManager")
    sk = _value(sm, "ActiveSketch")
    entered = sk is None
    if entered:
        # 退出态下 InsertSketch(True) 只有在"选中草图特征"时才进入编辑，
        # 否则会新建一张空草图。所以先选中已有草图特征。
        feat = None
        for _n, kind, f in tree_items(doc):
            if kind == "ProfileFeature":
                if sketch and not (sketch == _n or sketch in _n):
                    continue
                feat = f
                break
        if feat is None:
            info["code"] = "NO_PROFILE_FEATURE"
            return info
        try:
            feat.Select2(False, 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            _value(sm, "InsertSketch", True)  # 进入草图编辑
        except Exception as exc:  # noqa: BLE001
            info["code"] = "ENTER_SKETCH_FAILED:%s" % exc
            return info
        sk = _value(sm, "ActiveSketch")
    if sk is None:
        info["code"] = "SKETCH_NOT_ACTIVE"
        return info

    segs = []
    try:
        segs = list(_value(sk, "GetSketchSegments"))
    except Exception as exc:  # noqa: BLE001
        info["code"] = "SEGMENTS_FAILED:%s" % exc

    vseg = _match_segment(segs, seg_a)
    hseg = _match_segment(segs, seg_b)
    if vseg is not None and _seg_is_horizontal(vseg) is True:
        vseg, hseg = hseg, vseg
    if vseg is None or hseg is None:
        auto_v = auto_h = None
        for seg in segs:
            hor = _seg_is_horizontal(seg)
            if hor is False and auto_v is None:
                auto_v = seg
            elif hor is True and auto_h is None:
                auto_h = seg
        vseg = vseg or auto_v
        hseg = hseg or auto_h
    if vseg is None or hseg is None:
        info["code"] = "NO_BASELINE_PAIR"
        if entered:
            try:
                _value(sm, "InsertSketch", True)
            except Exception:  # noqa: BLE001
                pass
        return info

    clear = _empty_callout()
    _clear_selection(doc)
    ok1 = ok2 = False
    try:
        ok1 = bool(_value(vseg, "Select3", False, 2, clear))
        ok2 = bool(_value(hseg, "Select3", True, 4, clear))
    except Exception as exc:  # noqa: BLE001
        info["code"] = "SELECT3_FAILED:%s" % exc
    try:
        v_pts = _seg_endpoints_mm(vseg)
        h_pts = _seg_endpoints_mm(hseg)
        info["baseline"] = {
            "vertical_mm": [[round(v_pts[0][0], 3), round(v_pts[0][1], 3)],
                            [round(v_pts[1][0], 3), round(v_pts[1][1], 3)]],
            "horizontal_mm": [[round(h_pts[0][0], 3), round(h_pts[0][1], 3)],
                              [round(h_pts[1][0], 3), round(h_pts[1][1], 3)]],
            "selected": [ok1, ok2],
        }
    except Exception:  # noqa: BLE001
        pass

    rv = None
    try:
        rv = int(_value(sk, "AutoDimension2", 1, 1, -1, 1, -1))
    except Exception as exc:  # noqa: BLE001
        info["code"] = "AUTODIM_FAILED:%s" % exc
    info["return_code"] = rv
    try:
        _value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    _clear_selection(doc)
    if entered:
        try:
            _value(sm, "InsertSketch", True)  # 退出草图
        except Exception:  # noqa: BLE001
            pass
    info["ok"] = rv == 0
    if rv is not None and rv != 0 and info["code"] is None:
        info["code"] = "AUTODIM_RETURN_%s" % rv
    return info


def _select_sketch_segments(doc, endpoints_a, endpoints_b):
    """退出草图后按端点匹配选中两段（Select2：首段非累加、次段累加，v16 路径）。

    返回 (segs_a, segs_b)。
    """
    sm = doc.SketchManager
    try:
        _value(sm, "InsertSketch", True)  # 退出草图（AddDimension2 只认退出态）
    except Exception:  # noqa: BLE001
        pass
    try:
        segs = list(_value(sm.ActiveSketch, "GetSketchSegments"))
    except Exception:  # noqa: BLE001
        segs = []
    want_a = [(float(p[0]), float(p[1])) for p in endpoints_a]
    want_b = [(float(p[0]), float(p[1])) for p in endpoints_b]

    def match(seg, want):
        try:
            sp = _value(seg, "GetStartPoint")
            ep = _value(seg, "GetEndPoint")
            if isinstance(sp, (tuple, list)):
                start = (float(sp[0]) / MM, float(sp[1]) / MM)
            else:
                start = (float(sp.X) / MM, float(sp.Y) / MM)
            if isinstance(ep, (tuple, list)):
                end = (float(ep[0]) / MM, float(ep[1]) / MM)
            else:
                end = (float(ep.X) / MM, float(ep.Y) / MM)
        except Exception:  # noqa: BLE001
            return False
        for w in want:
            if ((abs(start[0] - w[0]) < 1e-2 and abs(start[1] - w[1]) < 1e-2)
                    or (abs(end[0] - w[0]) < 1e-2 and abs(end[1] - w[1]) < 1e-2)):
                return True
        return False

    segs_a = [s for s in segs if match(s, want_a)]
    segs_b = [s for s in segs if match(s, want_b)]
    if segs_a:
        _clear_selection(doc)
        if not _select(segs_a[0]):
            return [], []
    for s in segs_b:
        try:
            if not bool(_value(s, "Select2", True, 0)):
                break
        except Exception:  # noqa: BLE001
            break
    return segs_a, segs_b


# ---------------------------------------------------------------------------
# 特征函数（hole / pattern / fillet / chamfer / shell）——选择层 + 特征。
# 真机验证状态：孔与阵列已真机通过（2026-12-08）；圆角/倒角/抽壳待真机。
# ---------------------------------------------------------------------------


def _require_selection(doc):
    n = 0
    try:
        n = int(_value(doc.SelectionManager, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        pass
    if n < 1:
        raise SwError("COM_ERROR：当前没有选中任何面/边（先用 sw_feat_pick 选）")


def hole(doc, points, diameter_mm, end="through_all", depth_mm=None) -> dict[str, Any]:
    """孔：在 front 平面（z=0）按给定点打圆孔（草图圆 + 切除几何等价）。"""
    _require_part(doc, "打孔")
    if not points:
        raise SwError("BAD_REQUEST：points 不能为空")
    if float(diameter_mm) <= 0:
        raise SwError("BAD_REQUEST：diameter_mm 必须为正")
    end = (end or "through_all").strip().lower()
    if end not in ("through_all", "blind"):
        raise SwError("BAD_REQUEST：end 只能是 through_all / blind")
    if end == "blind" and depth_mm is None:
        raise SwError("BAD_REQUEST：blind 孔需要 depth_mm")
    sm = doc.SketchManager
    sm.InsertSketch(True)
    _draw_entities(sm, [
        {"type": "circle", "center": list(points[0]), "diameter": float(diameter_mm)}
    ])
    sm.InsertSketch(True)
    # 新草图 = 刚退出草图后 SW 加进来的最后一个特征，不读整树
    sketch_feat = _value(doc.Extension, "GetLastFeatureAdded")
    created = [str(_value(sketch_feat, "Name"))] if sketch_feat is not None else []
    if not created or not created[-1]:
        raise SwError("COM_NULL：草图圆没建出来")
    profile = find_feature(doc, created[-1])
    if profile is None:
        raise SwError("NO_ACTIVE_DOC：找不到新草图")
    _clear_selection(doc)
    if not _select(profile):
        raise SwError("COM_ERROR：选不中草图")
    cond = 4 if end == "through_all" else 1
    depth_val = float(depth_mm) if end == "blind" else 0.0
    feature = _value(
        doc.FeatureManager, "FeatureCut4",
        False, False, False,
        cond, cond,
        depth_val * MM, depth_val * MM,
        False, False, False, False,
        0.0, 0.0,
        False, False, False, False,
        False, True, True,
        False, False, False,
        0, 0.0, False,
        True,
    )
    if feature is None:
        rollback(doc, created)
        raise SwError("COM_NULL：孔的切除没生成")
    cut_name = ""
    try:
        cut_name = str(_value(feature, "Name"))
    except Exception:  # noqa: BLE001
        cut_name = ""
    return {
        "op": "hole",
        "name": cut_name,
        "sketch": created[-1],
        "diameter_mm": float(diameter_mm),
        "end": end,
        "depth_mm": float(depth_mm) if end == "blind" else None,
        "points": [list(p[:3]) for p in points],
    }


def _auto_axis(doc):
    for _name, kind, feat in tree_items(doc):
        if kind == "RefAxis":
            return _name
    return None


def pattern(doc, feature, kind="linear", count=2, spacing_mm=10.0, angle_deg=0.0,
            equal_spacing=True, flip=False, flip2=False, geometry_pattern=False) -> dict[str, Any]:
    """阵列：feature 为种子特征名（特征树准确名）。"""
    _require_part(doc, "阵列")
    if not feature:
        raise SwError("BAD_REQUEST：feature 不能为空")
    if int(count) < 2:
        raise SwError("BAD_REQUEST：count 至少 2")
    if kind not in ("linear", "circular"):
        raise SwError("BAD_REQUEST：kind 只能是 linear / circular")
    feat = find_feature(doc, feature)
    if feat is None:
        raise SwError(f"NO_ACTIVE_DOC：找不到特征 {feature!r}")
    _clear_selection(doc)
    if not _select(feat):
        raise SwError("COM_ERROR：选不中种子特征")
    method = "FeatureLinearPattern2" if kind == "linear" else "FeatureCircularPattern2"
    total_angle = float(angle_deg) if (kind == "circular" and not equal_spacing) else float(angle_deg) * float(count)
    if kind == "linear":
        args = (int(count), float(spacing_mm) * MM, False, False,
                False, False, False, False,
                False, False, False, False, False,
                bool(geometry_pattern), False, False)
    else:
        args = (int(count), float(total_angle) * MM,
                0.0, 0.0, 0.0,
                False, False, False, False, False,
                bool(geometry_pattern), False, False, False, False)
    try:
        created = _value(doc.FeatureManager, method, *args)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：{method} 调用失败（{exc}）") from exc
    if created is None:
        raise SwError(f"COM_NULL：{method} 没生成阵列")
    try:
        instances = int(_value(created, "GetInstancesCount"))
    except Exception:  # noqa: BLE001
        # 取不到实测就明确报"未校验"，绝不拿请求值冒充（齿轮阵列事故的教训）。
        instances = None
    return {
        "op": "pattern",
        "name": str(_value(created, "Name")),
        "method": method,
        "feature": feature,
        "kind": kind,
        "count": int(count),
        "totalAngleDeg": total_angle if kind == "circular" else None,
        "instances": instances,
        "instancesVerified": instances is not None,
    }


def fillet(doc, edges, radius_mm) -> dict[str, Any]:
    """圆角：edges 为边中点 [x,y,z] 数组。"""
    _require_part(doc, "圆角")
    if not edges:
        raise SwError("BAD_REQUEST：edges 不能为空")
    if float(radius_mm) <= 0:
        raise SwError("BAD_REQUEST：radius_mm 必须为正")
    _clear_selection(doc)
    for p in edges:
        pt = [float(v) for v in p][:3] + [0.0] * (3 - len(p[:3]))
        _pick_by_ray(doc, pt, type_wanted=1, append=True)
    picked = _picked_objects(doc)
    if not picked:
        raise SwError("COM_ERROR：一条边都没选中（射线打不中，检查 edges 中点是否真在实体棱上）")
    try:
        # 边已在选择集里，RadiusCount/Radius 传 0 让 SW 用当前选择集：
        # 传 (len(picked), picked) 会报 -2147352571「类型不匹配」（2026-12-10 实测）。
        feat = _value(doc.FeatureManager, "FeatureFillet3", 2, float(radius_mm) * MM,
                      0, 0, 0, 0, 0, 0, None, None, None, None, None, None)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：FeatureFillet3 失败（{exc}）") from exc
    if feat is None:
        raise SwError("COM_NULL：圆角没生成")
    return {"op": "fillet", "name": str(_value(feat, "Name")), "radius_mm": float(radius_mm)}


def chamfer(doc, edges, width_mm, angle_deg=45.0) -> dict[str, Any]:
    """倒角：edges 为边中点 [x,y,z] 数组。"""
    _require_part(doc, "倒角")
    if not edges:
        raise SwError("BAD_REQUEST：edges 不能为空")
    if float(width_mm) <= 0:
        raise SwError("BAD_REQUEST：width_mm 必须为正")
    _clear_selection(doc)
    for p in edges:
        pt = [float(v) for v in p][:3] + [0.0] * (3 - len(p[:3]))
        _pick_by_ray(doc, pt, type_wanted=1, append=True)
    picked = _picked_objects(doc)
    if not picked:
        raise SwError("COM_ERROR：一条边都没选中（射线打不中，检查 edges 中点是否真在实体棱上）")
    try:
        # 本机 SW2024 没有 FeatureManager.FeatureChamfer，只有 InsertFeatureChamfer
        # （ChamferType=1）。边靠当前选择集，不再传数组。
        feat = _value(doc.FeatureManager, "InsertFeatureChamfer",
                      1, 1, float(width_mm) * MM, math.radians(float(angle_deg)),
                      float(width_mm) * MM, 0, 0, 0)
    except Exception as exc:  # noqa: BLE001
        raise SwError(f"COM_ERROR：InsertFeatureChamfer 失败（{exc}）") from exc
    if feat is None:
        raise SwError("COM_NULL：倒角没生成")
    return {"op": "chamfer", "name": str(_value(feat, "Name")),
            "width_mm": float(width_mm), "angle_deg": float(angle_deg)}


def shell(doc, faces, thickness_mm, outward=False) -> dict[str, Any]:
    """抽壳：faces 为要移除的面中心 [x,y,z] 数组；空数组=封闭抽壳。"""
    _require_part(doc, "抽壳")
    if float(thickness_mm) <= 0:
        raise SwError("BAD_REQUEST：thickness_mm 必须为正")
    _clear_selection(doc)
    if faces:
        for p in faces:
            pt = [float(v) for v in p][:3] + [0.0] * (3 - len(p[:3]))
            _pick_by_ray(doc, pt, type_wanted=2, append=True)
        picked = _picked_objects(doc)
        if not picked:
            raise SwError("COM_ERROR：一个面都没选中（射线打不中，检查面中心坐标是否真在实体面上）")
        try:
            # InsertFeatureShell 是 IModelDoc2 的方法，不在 FeatureManager 上
            # （挂错对象报「<unknown>.InsertFeatureShell」）；面靠当前选择集。
            feat = doc.InsertFeatureShell(float(thickness_mm) * MM, bool(outward))
        except Exception as exc:  # noqa: BLE001
            raise SwError(f"COM_ERROR：抽壳失败（{exc}）") from exc
    else:
        try:
            feat = doc.InsertFeatureShell(float(thickness_mm) * MM, bool(outward))
        except Exception as exc:  # noqa: BLE001
            raise SwError(f"COM_ERROR：封闭抽壳失败（{exc}）") from exc
    # 返回值恒 None（InsertFeatureShell 无返回值），按树里最后一个特征认。
    if feat is None:
        feat = _value(doc.Extension, "GetLastFeatureAdded")
    if feat is None:
        raise SwError("COM_NULL：抽壳没生成")
    return {"op": "shell", "name": str(_value(feat, "Name")),
            "thickness_mm": float(thickness_mm), "outward": bool(outward)}


# ──────────────────────── 工程图（2026-12-10 新增）────────────────────────
# 实测结论（probe_dwg1 / probe_dwg2，SW2024 SP0.1 中文版）：
#   · `NewDocument("gb_a4.drwdot", 0,0,0)` 直接出图纸，typeId=3，不需要 NewDrawing2；
#   · `CreateDrawViewFromModelView3` **只认中文视图名**：`*前视`/`*上视`/`*右视`/`*等轴测`
#     全部成功（每个 0.22–0.28 s，命名 工程图视图1..4）；英文 `*Front`/`*Top`/`*Right`/
#     `*Isometric` **一律返回 None 且耗时 0.00 s**（不是拒绝，是根本没找）。
#     所以候选链必须"本地化名在前、英文名兜底"，且每次尝试都要记账。
#   · 视图枚举不能用 GetViews（那是 tuple 的 tuple，取 .Name 会 AttributeError），
#     要走 GetFirstView → GetNextView 链；链头第一个是"图纸N"本身，不是视图。
#   · `View.Position` 是图纸坐标（米），但**不是几何中心**（前视 Position(0.08,0.13)
#     实际图形中心约 y=0.096）。布局经验值见 DRAWING_LAYOUT，改的时候看截图调。
#   · 模型必须先落盘：CreateDrawViewFromModelView3 吃的是文件路径，没存盘的件出不了图。

def drawing_template_dir() -> str:
    """工程图模板目录（不写死版本/路径）：SW_FORGE_DRAWING_TEMPLATE_DIR > ProgramData 下各版本 templates。"""
    env = os.environ.get("SW_FORGE_DRAWING_TEMPLATE_DIR", "").strip()
    if env:
        return os.path.expanduser(os.path.expandvars(env))
    root = os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "SOLIDWORKS")
    cands = []
    if os.path.isdir(root):
        for ent in sorted(os.listdir(root), reverse=True):
            t = os.path.join(root, ent, "templates")
            if os.path.isdir(t):
                cands.append(t)
    for t in cands:
        if os.path.isfile(os.path.join(t, "gb_a4.drwdot")):
            return t
    return cands[0] if cands else os.path.join(root, "SOLIDWORKS 2024", "templates")

# 纸张关键字 → (模板文件名, 图幅 mm)
DRAWING_TEMPLATES: dict[str, tuple[str, tuple[float, float]]] = {
    "a4": ("gb_a4.drwdot", (297.0, 210.0)),
    "a4p": ("gb_a4p.drwdot", (210.0, 297.0)),
    "a3": ("gb_a3.drwdot", (420.0, 297.0)),
    "a2": ("gb_a2.drwdot", (594.0, 420.0)),
    "a1": ("gb_a1.drwdot", (841.0, 594.0)),
    "a0": ("gb_a0.drwdot", (1189.0, 841.0)),
}

# 视图类型 → 候选名（本地化名在前；英文名只在英文版 SW 上才会命中）
DRAWING_VIEW_NAMES: dict[str, list[str]] = {
    "front": ["*前视", "*Front"],
    "back": ["*后视", "*Back"],
    "left": ["*左视", "*Left"],
    "right": ["*右视", "*Right"],
    "top": ["*上视", "*Top"],
    "bottom": ["*下视", "*Bottom"],
    "iso": ["*等轴测", "*Isometric"],
    "dimetric": ["*二等轴测", "*Dimetric"],
    "trimetric": ["*三等轴测", "*Trimetric"],
    "current": ["*当前模型视图", "*Current Model View"],
}

# A4 横放的默认布局（图纸坐标 mm = 视图 outline 中心；实测 scale 必须压到 1:1，
# 模板默认给 2:1，六十字的件会顶到图框边）。三视图保持标准对齐：
# 前视与上视同 X、前视与右视同 Y。
DRAWING_LAYOUT: dict[str, dict[str, tuple[float, float]]] = {
    "a4": {
        "front": (75.0, 110.0),
        "top": (75.0, 150.0),
        "right": (135.0, 110.0),
        "iso": (215.0, 128.0),
    },
    "a3": {
        "front": (105.0, 160.0),
        "top": (105.0, 215.0),
        "right": (185.0, 160.0),
        "iso": (310.0, 180.0),
    },
}


def drawing_template_path(paper: str = "a4") -> tuple[str, tuple[float, float]]:
    """纸张关键字 / 模板全路径 → (模板路径, 图幅 mm)。"""
    key = str(paper or "a4").strip().lower()
    if key in DRAWING_TEMPLATES:
        name, size = DRAWING_TEMPLATES[key]
        return os.path.join(drawing_template_dir(), name), size
    if os.path.isfile(paper):
        return paper, (297.0, 210.0)
    raise SwError(
        "BAD_REQUEST：不认识的图纸模板 %r。可用：%s，或给 .drwdot 全路径"
        % (paper, " / ".join(sorted(DRAWING_TEMPLATES)))
    )


def _drawing_views(drw) -> list[dict[str, Any]]:
    """枚举图纸里的视图对象（跳过"图纸N"本身）。"""
    out: list[dict[str, Any]] = []
    try:
        v = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while v is not None and guard < 200:
        guard += 1
        try:
            name = str(_value(v, "Name"))
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            item = {"name": name}
            for key, attr, factor in (
                ("positionMm", "Position", 1000.0),
                ("outlineMm", "GetOutline", 1000.0),
            ):
                try:
                    raw = _value(v, attr) or []
                    item[key] = [round(float(x) * factor, 2) for x in raw]
                except Exception:  # noqa: BLE001
                    item[key] = None
            try:
                item["viewType"] = int(_value(v, "GetType"))
            except Exception:  # noqa: BLE001
                item["viewType"] = None
            try:
                item["scale"] = round(float(_value(v, "ScaleDecimal")), 4)
            except Exception:  # noqa: BLE001
                item["scale"] = None
            out.append(item)
        try:
            v = _value(v, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _fit_views_in_sheet(drw, made: list[dict[str, Any]], paper_size, margin_mm: float = 4.0):
    """把越出图框的视图挪回来（默认落位只按图纸比例猜，不按真实轮廓）。

    2026-12-14 起的兜底：#4 手轮 Ø220 两视图按默认落位建出来，前视视图轮廓
    x 从 −10.94 到 220.94（左半截跑到图框外），人看着像"视图被裁了"。
    这里按 `GetOutline`（图纸 mm）算一次，越界就平移，再回读确认。
    """
    report = []
    moved_names: list[str] = []
    if not paper_size:
        return report
    width_mm, height_mm = float(paper_size[0]), float(paper_size[1])
    by_name = {h["view"]: h for h in made}
    guard = 0
    vv = _value(drw, "GetFirstView")
    while vv is not None and guard < 200:
        guard += 1
        name = str(_value(vv, "Name") or "")
        hit = by_name.get(name)
        if hit is not None:
            try:
                outline = _view_outline_mm(vv)
                pos = _value(vv, "Position") or (0.0, 0.0, 0.0)
                px, py = float(pos[0]) / MM, float(pos[1]) / MM
                dx = dy = 0.0
                w = outline[2] - outline[0]
                h = outline[3] - outline[1]
                avail_w = width_mm - 2 * margin_mm
                avail_h = height_mm - 2 * margin_mm
                if w > avail_w or h > avail_h:
                    # 1:1 下真放不进图框（例：Ø220 等轴测轮廓 196×298 > A3 可用 289）。
                    # 这种不硬塞：给建议比例，把视图**居中**摆放，别一边进一边出。
                    item_extra = {"oversize": True,
                                  "suggestedScale": round(min(avail_w / w, avail_h / h), 3)}
                    dx = (width_mm - w) / 2.0 - outline[0]
                    dy = (height_mm - h) / 2.0 - outline[1]
                else:
                    item_extra = {}
                    if outline[0] - margin_mm < 0:
                        dx = margin_mm - outline[0]
                    elif outline[2] + margin_mm > width_mm:
                        dx = (width_mm - margin_mm) - outline[2]
                    if outline[1] - margin_mm < 0:
                        dy = margin_mm - outline[1]
                    elif outline[3] + margin_mm > height_mm:
                        dy = (height_mm - margin_mm) - outline[3]
                item = {"view": name, "outlineMm": outline, "movedMm": [round(dx, 2), round(dy, 2)]}
                item.update(item_extra)
                if abs(dx) > 0.01 or abs(dy) > 0.01:
                    # Position 的单位是**米**（View.Position 读写都是 m），
                    # dx/dy 是图纸 mm —— 必须 *MM，否则视图会被挪到 119.94 m 外，
                    # GetOutline 回读直接变成 119824 这种数（第一次就踩了）。
                    vv.Position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                                          ((px + dx) * MM, (py + dy) * MM, 0.0))
                    # 注意：**移完立刻 GetOutline 读到的是位置本身**（还按 mm 报，
                    # ×1000 之后变成 119824 这种鬼数）。所以这里只记预测值，
                    # 真实轮廓等结尾 rebuild+redraw 之后第二遍再读。
                    item["outlinePredictedMm"] = [round(outline[0] + dx, 2),
                                                  round(outline[1] + dy, 2),
                                                  round(outline[2] + dx, 2),
                                                  round(outline[3] + dy, 2)]
                    moved_names.append(name)
                    hit["fitMm"] = [round(dx, 2), round(dy, 2)]
                report.append(item)
            except Exception as exc:  # noqa: BLE001
                report.append({"view": name, "error": f"{type(exc).__name__}: {str(exc)[:90]}"})
        try:
            vv = _value(vv, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass
    if moved_names:
        # 视图挪过之后必须重建一次，GetOutline 才会回到真实轮廓口径。
        try:
            drw.EditRebuild3()
        except Exception:  # noqa: BLE001
            pass
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass
        after = {}
        guard = 0
        vv = _value(drw, "GetFirstView")
        while vv is not None and guard < 200:
            guard += 1
            nm = str(_value(vv, "Name") or "")
            if nm in moved_names:
                try:
                    after[nm] = _view_outline_mm(vv)
                except Exception:  # noqa: BLE001
                    pass
            try:
                vv = _value(vv, "GetNextView")
            except Exception:  # noqa: BLE001
                break
        for item in report:
            nm = item.get("view")
            if nm in after and after[nm] is not None:
                item["outlineAfterMm"] = after[nm]
    return report


def _view_objects_by_name(drw) -> dict[str, Any]:
    """枚举图纸视图 COM 对象（跳过图纸本身），按视图名索引。"""
    out: dict[str, Any] = {}
    try:
        vv = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while vv is not None and guard < 200:
        guard += 1
        try:
            name = str(_value(vv, "Name") or "")
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            out[name] = vv
        try:
            vv = _value(vv, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _auto_layout_views(drw, made: list[dict[str, Any]], paper_size,
                       margin_mm: float = 10.0, gap_mm: float = 12.0) -> dict[str, Any]:
    """按实际视图轮廓自动排版（标准三视图对齐 + 避让右下标题栏）。

    与旧 _fit_views_in_sheet 的区别：旧逻辑只把越界视图推回纸内，默认落位重叠
    或等轴测图偏移时不管；这里先量每个视图真实 outline（mm），按
    front/top/right/iso 的标准关系重新排：前视与上视同中心 X、前视与右视同中心 Y，
    等轴测放右侧，块整体居中，并预留右下角标题栏区域。非四标准视图走网格排版。
    只移动视图，不改比例；放不下时报告 overflow/layoutWarnings，不硬缩。
    """
    if not paper_size:
        return {"mode": "skipped", "views": [], "movedCount": 0}
    width_mm, height_mm = float(paper_size[0]), float(paper_size[1])
    margin = max(0.0, float(margin_mm))
    gap = max(0.0, float(gap_mm))
    avail_w = width_mm - 2.0 * margin
    avail_h = height_mm - 2.0 * margin
    if avail_w <= 0 or avail_h <= 0:
        return {"mode": "skipped", "views": [], "movedCount": 0,
                "note": "图纸幅面小于安全边，跳过自动布局"}

    objs = _view_objects_by_name(drw)
    kind_of = {str(h.get("view")): str(h.get("kind") or h.get("view"))
               for h in made if h.get("view")}
    items: list[dict[str, Any]] = []
    for name, view in objs.items():
        if name not in kind_of:
            continue
        outline = _view_outline_mm(view)
        if not outline:
            continue
        items.append({
            "name": name, "kind": kind_of[name],
            "outline": outline,
            "w": max(0.0, outline[2] - outline[0]),
            "h": max(0.0, outline[3] - outline[1]),
        })
    if not items:
        return {"mode": "skipped", "views": [], "movedCount": 0,
                "note": "没有可读取 outline 的模型视图"}

    kinds = {it["kind"] for it in items}
    by_kind = {it["kind"]: it for it in items}
    std_set = {"front", "top", "right", "iso"}
    # 标题栏预留区（右下角）：A2≈180×60，小图按幅面缩小；只用于避让判断。
    reserve_w = min(180.0, max(80.0, width_mm * 0.34))
    reserve_h = min(60.0, max(36.0, height_mm * 0.15))
    reserve = [width_mm - margin - reserve_w, margin,
               width_mm - margin, margin + reserve_h]
    layout_warnings: list[str] = []
    eps = 1e-6

    desired: dict[str, list[float]] = {}
    mode = "grid"
    block_mm: dict[str, float] | None = None
    overflow = False
    if kinds and kinds.issubset(std_set) and "front" in by_kind:
        front = by_kind["front"]
        top = by_kind.get("top")
        right = by_kind.get("right")
        iso = by_kind.get("iso")
        col1_w = max(front["w"], top["w"] if top else 0.0)
        col1_h = front["h"] + ((gap + top["h"]) if top else 0.0)
        total_w = col1_w
        if right:
            total_w += gap + right["w"]
        if iso:
            total_w += gap + iso["w"]
        # 上视只叠在前视下方；右视/等轴测可以比前视+上视更高，不能把它们
        # 的整高再加一遍 gap+top，否则 A2 船锚 354.8 mm 会被误算成 417.8 mm。
        total_h = max(col1_h, right["h"] if right else 0.0,
                      iso["h"] if iso else 0.0)
        if total_w <= avail_w + eps and total_h <= avail_h + eps:
            mode = "standard"
            left = margin + max(0.0, (avail_w - total_w) / 2.0)
            bottom = margin + max(0.0, (avail_h - total_h) / 2.0)
            rel: dict[str, list[float]] = {}

            def _put(kind, x0, y0, item):
                rel[kind] = [x0, y0, x0 + item["w"], y0 + item["h"]]

            front_y0 = bottom + ((gap + top["h"]) if top else 0.0)
            fx0 = left
            _put("front", fx0, front_y0, front)
            if top:
                fcx = fx0 + front["w"] / 2.0
                _put("top", fcx - top["w"] / 2.0, bottom, top)
            cur_x = left + col1_w + gap
            if right:
                front_cy = front_y0 + front["h"] / 2.0
                _put("right", cur_x, front_cy - right["h"] / 2.0, right)
                cur_x += right["w"] + gap
            if iso:
                block_cy = bottom + total_h / 2.0
                _put("iso", cur_x, block_cy - iso["h"] / 2.0, iso)
            # 标题栏避让：逐个视图检查右下预留区；能单独上移就让开，不再
            # 为省等轴测的空间把整块顶出纸外。移不动的记 warning。
            for kind, rect in list(rel.items()):
                if (rect[2] > reserve[0] and rect[0] < reserve[2]
                        and rect[3] > reserve[1] and rect[1] < reserve[3]):
                    need = reserve[3] - rect[1]
                    if rect[3] + need <= height_mm - margin + eps:
                        rect[1] += need
                        rect[3] += need
                    else:
                        layout_warnings.append(
                            "%s 与右下标题栏预留区重叠约 %.1f mm，纸面高度不足无法完全避让"
                            % (by_kind[kind]["name"], need))
            for kind, rect in rel.items():
                desired[by_kind[kind]["name"]] = list(rect)
            block_mm = {"left": round(left, 2), "bottom": round(bottom, 2),
                        "width": round(total_w, 2), "height": round(total_h, 2)}
        else:
            overflow = True
            layout_warnings.append(
                "标准视图总尺寸 %.1f×%.1f mm 超出可用区 %.1f×%.1f mm，已退回网格排版"
                % (total_w, total_h, avail_w, avail_h))

    if mode == "grid":
        order_key = {"front": 0, "top": 1, "right": 2, "bottom": 3,
                     "left": 4, "back": 5, "iso": 6}
        seq = sorted(items, key=lambda it: (order_key.get(it["kind"], 20),
                                             it["name"]))
        rows: list[list[dict[str, Any]]] = []
        cur: list[dict[str, Any]] = []
        cur_w = 0.0
        for it in seq:
            add = it["w"] + (gap if cur else 0.0)
            if cur and cur_w + add > avail_w + eps:
                rows.append(cur)
                cur = [it]
                cur_w = it["w"]
            else:
                cur.append(it)
                cur_w += add
        if cur:
            rows.append(cur)
        row_ws = [sum(it["w"] for it in row) + gap * (len(row) - 1) for row in rows]
        row_hs = [max(it["h"] for it in row) for row in rows]
        total_w = max(row_ws) if row_ws else 0.0
        total_h = sum(row_hs) + gap * (len(rows) - 1 if rows else 0)
        if total_w > avail_w + eps or total_h > avail_h + eps:
            overflow = True
            layout_warnings.append(
                "网格排版总尺寸 %.1f×%.1f mm 超出可用区 %.1f×%.1f mm，部分视图可能越界"
                % (total_w, total_h, avail_w, avail_h))
        left = margin + max(0.0, (avail_w - total_w) / 2.0)
        block_top = height_mm - margin - max(0.0, (avail_h - total_h) / 2.0)
        # 网格从顶部往下排；y 轴向上，所以 row 底 = row 顶 - row_h。
        for row, rw, rh in zip(rows, row_ws, row_hs):
            x = left + max(0.0, (total_w - rw) / 2.0)
            row_bottom = block_top - rh
            for it in row:
                y0 = row_bottom + (rh - it["h"]) / 2.0
                desired[it["name"]] = [x, y0, x + it["w"], y0 + it["h"]]
                x += it["w"] + gap
            block_top -= rh + gap
            # 若与右下标题栏预留区重叠，把该行整体上移（在纸内能移多少移多少）。
            row_names = [it["name"] for it in row]
            hit = False
            shift = 0.0
            for nm in row_names:
                r = desired[nm]
                if (r[2] > reserve[0] and r[0] < reserve[2]
                        and r[3] > reserve[1] and r[1] < reserve[3]):
                    hit = True
                    shift = max(shift, r[3] - reserve[1])
            if hit and shift > eps:
                top_room = max(0.0, height_mm - margin - max(
                    desired[nm][3] for nm in row_names))
                dy = min(shift, top_room)
                for nm in row_names:
                    r = desired[nm]
                    desired[nm] = [r[0], r[1] + dy, r[2], r[3] + dy]
                if shift - dy > eps:
                    layout_warnings.append(
                        "网格布局与右下标题栏仍有约 %.1f mm 重叠空间不足" % (shift - dy))
        block_mm = {"left": round(left, 2),
                    "bottom": round(min(r[1] for r in desired.values()), 2),
                    "width": round(total_w, 2), "height": round(total_h, 2)}

    # 应用平移：View.Position 是米；平移量由 outline 差值（mm）算最稳。
    moves: list[dict[str, Any]] = []
    moved_names: set[str] = set()
    for it in items:
        name = it["name"]
        dest = desired.get(name)
        if not dest:
            continue
        cur = it["outline"]
        dx = dest[0] - cur[0]
        dy = dest[1] - cur[1]
        rec = {"name": name, "kind": it["kind"],
               "fromOutlineMm": cur,
               "targetOutlineMm": [round(dest[0], 2), round(dest[1], 2),
                                   round(dest[2], 2), round(dest[3], 2)],
               "movedMm": [round(dx, 2), round(dy, 2)]}
        if abs(dx) > 0.01 or abs(dy) > 0.01:
            try:
                view = objs[name]
                pos = _value(view, "Position") or (0.0, 0.0, 0.0)
                px, py = float(pos[0]) / MM, float(pos[1]) / MM
                view.Position = VARIANT(
                    pythoncom.VT_ARRAY | pythoncom.VT_R8,
                    ((px + dx) * MM, (py + dy) * MM, 0.0))
                moved_names.add(name)
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        moves.append(rec)

    if moved_names:
        try:
            drw.EditRebuild3()
        except Exception:  # noqa: BLE001
            pass
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass
        after_objs = _view_objects_by_name(drw)
        for rec in moves:
            nm = rec["name"]
            if nm in after_objs:
                try:
                    rec["outlineAfterMm"] = _view_outline_mm(after_objs[nm])
                except Exception:  # noqa: BLE001
                    pass
    # 最终再检查与标题栏预留区的重叠（只报告，不改）。
    final_overlap = []
    for rec in moves:
        r = rec.get("outlineAfterMm") or rec.get("targetOutlineMm")
        if not r:
            continue
        if r[2] > reserve[0] and r[0] < reserve[2] and r[3] > reserve[1] and r[1] < reserve[3]:
            final_overlap.append(rec["name"])
    return {
        "mode": mode,
        "paperMm": [round(width_mm, 2), round(height_mm, 2)],
        "marginMm": round(margin, 2),
        "gapMm": round(gap, 2),
        "titleBlockReserveMm": [round(x, 2) for x in reserve],
        "blockMm": block_mm,
        "views": moves,
        "movedCount": len(moved_names),
        "overflow": overflow,
        "overlapsTitleBlock": final_overlap,
        "warnings": layout_warnings,
    }


def drawing_from_model(
    sw,
    model_path: str,
    views: list[str] | tuple = ("front", "top", "right", "iso"),
    paper: str = "a4",
    layout: dict | None = None,
    save_path: str | None = None,
    saver=None,
    scale: float | None = 1.0,
    title: str | None = None,
    code: str | None = None,
    material: str | None = None,
    auto_layout: bool | None = None,
    layout_margin_mm: float = 10.0,
    layout_gap_mm: float = 12.0,
    auto_annotate: bool = False,
    annotate_types: int = 32768,
    mark_model: bool = True,
    eliminate_duplicates: bool = True,
) -> dict[str, Any]:
    """从磁盘上的零件/装配投影出标准视图，返回图纸与每个视图的落位。

    `saver` 是保存函数（`saver(doc, path) -> dict`），由调用方注入：
    真正的 SaveAs 封装在 forge_server 里，这里直接 import 会循环导入。
    """
    model_path = os.path.abspath(model_path)
    if not os.path.isfile(model_path):
        raise SwError("NO_FILE：找不到模型文件 %s（工程图必须从磁盘读模型）" % model_path)
    tpl, paper_size = drawing_template_path(paper)
    if not os.path.isfile(tpl):
        raise SwError("NO_TEMPLATE：图纸模板不存在 %s" % tpl)

    kinds = [str(k).strip().lower() for k in (views or []) if str(k).strip()]
    if not kinds:
        raise SwError("BAD_REQUEST：views 不能为空")
    unknown = [k for k in kinds if k not in DRAWING_VIEW_NAMES]
    if unknown:
        raise SwError("BAD_REQUEST：不认识的视图 %s。可用：%s"
                      % ("、".join(unknown), " / ".join(DRAWING_VIEW_NAMES)))

    key = str(paper).strip().lower()
    do_auto_layout = (layout is None) if auto_layout is None else bool(auto_layout)
    spots = dict((layout or {}).get("spots") or {}) if isinstance(layout, dict) else {}
    if isinstance(layout, dict) and not spots:
        spots = {k: v for k, v in layout.items() if isinstance(v, (list, tuple)) and len(v) >= 2}
    if not spots:
        spots = dict(DRAWING_LAYOUT.get(key, DRAWING_LAYOUT["a4"]))
    # 没给位置的补到图框右下角错开摆，别叠在一起
    for i, k in enumerate(kinds):
        if k not in spots:
            spots[k] = (float(paper_size[0]) * 0.35 + i * 30.0, float(paper_size[1]) * 0.35)

    drw = _value(sw, "NewDocument", tpl, 0, 0, 0)
    if drw is None:
        raise SwError("NEW_FAILED：建不出工程图（模板 %s）" % tpl)
    _activate_doc(drw)

    attempts: list[dict[str, Any]] = []
    made: list[dict[str, Any]] = []
    for kind in kinds:
        x_mm, y_mm = float(spots[kind][0]), float(spots[kind][1])
        hit = None
        for cand in DRAWING_VIEW_NAMES[kind]:
            t0 = time.perf_counter()
            try:
                v = _value(drw, "CreateDrawViewFromModelView3",
                           model_path, cand, x_mm * MM, y_mm * MM, 0.0)
                ms = int((time.perf_counter() - t0) * 1000)
                ok = v is not None
                attempts.append({"kind": kind, "name": cand, "ok": ok, "ms": ms})
                if ok:
                    hit = {"kind": kind, "usedName": cand,
                           "view": str(_value(v, "Name")),
                           "xMm": x_mm, "yMm": y_mm, "ms": ms,
                           "_obj": v}
                    break
            except Exception as exc:  # noqa: BLE001
                attempts.append({"kind": kind, "name": cand, "ok": False,
                                 "ms": int((time.perf_counter() - t0) * 1000),
                                 "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
        if hit is None:
            tried = " → ".join(a["name"] for a in attempts if a["kind"] == kind)
            # 整张图纸都白做了，关掉再报，别留一个半成品抢活动位
            try:
                title = doc_title(drw)
                sw.CloseDoc(title)
            except Exception:  # noqa: BLE001
                pass
            raise SwError(
                "VIEW_FAILED：%s 视图建不出来（试过 %s）。"
                "中文版 SW 只认 `*前视` 这类本地化名，英文名会静默返回 None；"
                "另确认模型文件存在且能被本机 SW 打开。" % (kind, tried)
            )
        made.append(hit)

    # 比例必须**先把视图从"使用图纸比例"切出来，再写 ScaleDecimal**：
    # 新建的视图 `UseSheetScale=True`（模板图纸比例 2:1），此时 ScaleDecimal 是派生值，
    # 直接写会被覆盖回 2.0（probe_dwg5 定案）。
    # 另外两个坑：① `View.SetScale(...)` 在本机后期绑定下 AttributeError，只能属性赋值；
    # ② `CreateDrawViewFromModelView3` 返回的是临时 wrapper，对它赋值不落到真实视图上 ——
    #    必须重新 GetFirstView 遍历拿对象，按名字回填。
    if scale is not None:
        by_name = {h["view"]: h for h in made}
        vv = _value(drw, "GetFirstView")
        guard = 0
        while vv is not None and guard < 200:
            guard += 1
            nm = str(_value(vv, "Name") or "")
            hit = by_name.get(nm)
            if hit is not None:
                try:
                    vv.UseSheetScale = False
                    vv.ScaleDecimal = float(scale)
                    hit["scale"] = round(float(_value(vv, "ScaleDecimal")), 4)
                    try:
                        ratio = _value(vv, "ScaleRatio") or ()
                        hit["scaleRatio"] = [round(float(x), 4) for x in ratio]
                    except Exception:  # noqa: BLE001
                        hit["scaleRatio"] = None
                except Exception as exc:  # noqa: BLE001
                    hit["scale"] = None
                    hit["scaleError"] = f"{type(exc).__name__}: {str(exc)[:100]}"
            try:
                vv = _value(vv, "GetNextView")
            except Exception:  # noqa: BLE001
                break
        try:
            drw.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass
    for hit in made:
        hit.pop("_obj", None)

    # 图纸级比例也要显式压回 1:1：建完四视图后模板图纸比例会被带到 2:1，
    # 标题栏"比例"格链接的是图纸比例（不是各视图比例），不重置就显示 2:1。
    sheet_scale = None
    if scale is not None:
        try:
            sheet_scale = drawing_set_sheet_scale(drw, float(scale))
        except Exception as exc:  # noqa: BLE001
            sheet_scale = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 落位：默认走自动排版（按真实轮廓对齐 + 避开右下标题栏），显式 layout
    # 或 autoLayout=false 时沿用旧 _fit_views_in_sheet 的“仅推回越界视图”兜底。
    auto_layout_report = None
    if do_auto_layout:
        try:
            auto_layout_report = _auto_layout_views(
                drw, made, paper_size,
                margin_mm=float(layout_margin_mm),
                gap_mm=float(layout_gap_mm))
        except Exception as exc:  # noqa: BLE001
            auto_layout_report = {"mode": "error",
                                  "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    try:
        view_fit = _fit_views_in_sheet(drw, made, paper_size)
    except Exception as exc:  # noqa: BLE001
        view_fit = [{"error": f"{type(exc).__name__}: {str(exc)[:120]}"}]

    # 标题栏联动：gb_a2/gb_a4 模板标题栏是 $PRPSHEET 链接注释，必须直接改
    # INote 才能在图面显示；drawing_link_title 内会回读验证（notes.verified）。
    title_links = None
    if any(x is not None and str(x) != "" for x in (title, code, material)):
        try:
            title_links = drawing_link_title(
                drw, name=title, code=code, material=material,
                model_path=model_path, sw=sw, write_model=False)
        except Exception as exc:  # noqa: BLE001
            title_links = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    # 可选自动尺寸导入（对应界面「模型项目」）；默认关闭，避免不改标题栏的出图
    # 场景突然多出一堆尺寸。autoAnnotate=true 时默认先补 MarkedForDrawing。
    annotate_report = None
    if auto_annotate:
        try:
            model_doc = None
            try:
                model_doc = drawing_referenced_model(drw).get("doc")
            except Exception:  # noqa: BLE001
                model_doc = None
            annotate_report = drawing_import_dimensions(
                drw, view_name=(made[0]["view"] if made else None),
                all_views=True, types=int(annotate_types),
                eliminate_duplicates=bool(eliminate_duplicates),
                model_doc=model_doc, mark_model=bool(mark_model))
            try:
                annotate_report["diameterSymbols"] = drawing_normalize_diameter_symbols(drw)
            except Exception as exc:  # noqa: BLE001
                annotate_report["diameterSymbols"] = {
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        except Exception as exc:  # noqa: BLE001
            annotate_report = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}

    saved = None
    if save_path:
        save_path = os.path.abspath(save_path)
        os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
        if saver is None:
            raise SwError("BAD_REQUEST：给了 save_path 但没注入 saver")
        res = saver(drw, save_path) or {}
        if not res.get("ok"):
            raise SwError("SAVE_FAILED：图纸存不下来 %s（错误 %s）"
                          % (save_path, res.get("errors")))
        saved = save_path

    return {
        "ok": True,
        "op": "drawing",
        "drawing": doc_title(drw),
        "model": model_path,
        "template": os.path.basename(tpl),
        "paperMm": list(paper_size),
        "views": made,
        "viewObjects": _drawing_views(drw),
        "attempts": attempts,
        "sheetScale": sheet_scale,
        "titleLinks": title_links,
        "autoLayout": auto_layout_report,
        "viewFit": view_fit,
        "annotate": annotate_report,
        "saved": saved,
    }


# ──────────────── 工程图增强：比例 / 标题栏 / 标注 / 剖视（2026-12-11）────────────────
# 全部结论来自 probe_dwg_p2 / annot3 / section2 / section3 实机：
#   · 标题栏是图纸格式里的静态/链接注释，真实链接字段是「名称」「代号」「材料」；
#     「图样名称/图样代号/图号」不被引用。图纸级 $PRP 与模型级 $PRPSHEET 双写最稳。
#   · 建完四视图后图纸比例会被带到 2:1，必须 sheet.SetScale(1,1,False,False) 复位，
#     标题栏比例格链接的是图纸比例而非视图比例。
#   · InsertModelAnnotations4(0, 32768, AllViews, DuplicateDims, False,False,False,False)：
#     32768=swInsertDimensionsMarkedForDrawing；DuplicateDims=True 在 SW2024 表示
#     「消除重复」（官方文档原文 True to eliminate duplicate dimensions）。
#   · MarkedForDrawing 在 IDisplayDimension 上（不是 IDimension），get/set 成对。
#   · 剖视：激活父视图→SketchManager.CreateLine（模型坐标，米）→seg.Select2→
#     CreateSectionViewAt5(x,y,0,label,options,None,depth)。depth 必须非零（沿剖切
#     方向贯穿模型，米），传 0 会得到只有外框、无剖面线的空剖；options=1(NotAligned)
#     才能把视图放到指定图纸坐标，options=0 会被强制吸附到父视图投影位置造成重叠。
#     创建后 GetSection()→SetAutoHatch/SetPartialSection(False)，再 EditRebuild3。

DRAWING_TITLE_FIELDS = ("名称", "代号", "材料")


def drawing_set_sheet_scale(drw, scale: float = 1.0) -> dict[str, Any]:
    """把当前图纸（第一张）的图纸比例显式设为 scale（标题栏比例格跟随它）。"""
    names = _value(drw, "GetSheetNames")
    sheet = drw.Sheet(names[0])
    sheet.SetScale(float(scale), float(scale), False, False)
    return {"sheet": str(names[0]), "scale": float(scale)}


def _set_custom_properties(cpm, mapping: dict[str, Any]) -> dict[str, str]:
    """写自定义属性（30=文本，1=覆盖已有）。空值跳过。"""
    written: dict[str, str] = {}
    for key, val in mapping.items():
        if val is None or str(val) == "":
            continue
        cpm.Add3(str(key), 30, str(val), 1)
        written[str(key)] = str(val)
    return written


def get_custom_properties(cpm) -> dict[str, str]:
    """读全部自定义属性 名→值。

    本机后期绑定下 Get3(Field,UseCached) 报"非选择性参数"（ValOut/Resolved 是
    必需 byref），GetAll 也不能无参调用；正确姿势是 GetAll(Names,Types,Values)
    三个 VT_BYREF|VT_VARIANT，第三个才是值（第二个是类型码，30=文本）。
    """
    try:
        import pythoncom
        from win32com.client import VARIANT

        def _byref_variant():
            return VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)

        names, types, values = _byref_variant(), _byref_variant(), _byref_variant()
        cpm.GetAll(names, types, values)
        out: dict[str, str] = {}
        for name, val in zip(names.value or (), values.value or ()):
            out[str(name)] = val
        return out
    except Exception:  # noqa: BLE001
        return {}


def _find_open_model(sw, model_path: str | None):
    """按绝对路径在已打开文档里找模型（用于模型级 $PRPSHEET 双写）；找不到返回 None。"""
    if not model_path:
        return None
    try:
        target = os.path.normcase(os.path.abspath(model_path))
    except Exception:  # noqa: BLE001
        return None
    for doc in open_documents(sw):
        try:
            p = doc_path(doc) or ""
            if p and os.path.normcase(os.path.abspath(p)) == target:
                return doc
        except Exception:  # noqa: BLE001
            continue
    return None


def _drawing_sheet_notes(drw) -> list[Any]:
    """读图纸格式/标题栏里的全部注释（GetFirstView().GetNotes，只读）。

    gb_a2/gb_a4 的「图样名称 / 图样代号 / 材料」是图纸格式注释，不在
    Sheet.TitleBlock 特性里（本机 Sheet.TitleBlock 返回 None）；首视图即图纸本身，
    GetNotes 能拿到 94 条注释，其中标题栏字段的 PropertyLinkedText 是
    ``$PRPSHEET:"名称"`` 这类公式。GetText 返回的是已解析/占位后的显示文字。
    """
    try:
        view = _value(drw, "GetFirstView")
        notes = _value(view, "GetNotes")
    except Exception:  # noqa: BLE001
        return []
    if notes is None:
        return []
    try:
        return [n for n in notes if n is not None]
    except TypeError:
        return [notes]


def _note_record(note) -> dict[str, Any]:
    rec: dict[str, Any] = {"name": "", "text": "", "propertyLink": ""}
    for key, attr in (("name", "GetName"), ("text", "GetText"),
                      ("propertyLink", "PropertyLinkedText")):
        try:
            val = _value(note, attr)
        except Exception:  # noqa: BLE001
            val = ""
        rec[key] = str(val) if val is not None else ""
    return rec


def _title_field_of_note(text: str, link: str) -> str | None:
    """按显示文本或属性链接识别标题栏字段；不识别的注释返回 None。"""
    text = str(text or "")
    link = str(link or "")
    if "图样名称" in text or "图样名称" in link:
        return "名称"
    if "图样代号" in text or "图样代号" in link:
        return "代号"
    if (("材质" in text or "材料" in text)
            and ("未指定" in text or "<未指定>" in text)):
        return "材料"
    for key in re.findall(r'\$PRP(?:SHEET)?\s*:\s*"([^"]+)"', link):
        if key in ("名称", "图样名称"):
            return "名称"
        if key in ("代号", "图样代号"):
            return "代号"
        if key in ("材料", "材质"):
            return "材料"
    return None


def drawing_title_notes(drw, name: str | None = None, code: str | None = None,
                        material: str | None = None) -> dict[str, Any]:
    """直接改写图纸格式里的标题栏注释，确保图面真正显示名称/代号/材料。

    背景（2026-12-25 双钩船锚实机）：gb_a2 模板标题栏三格是
    ``$PRPSHEET:"名称" / "代号" / "材料"`` 链接；旧 drawing_link_title 只写
    图纸级自定义属性，模型没打开时标题栏仍是占位文字「图样名称 / 图样代号 /
    材质 <未指定>」，但 API 返回成功。这里按 PropertyLinkedText 或占位文字定位
    具体 INote，用 INote.SetText 写入最终文字并重建回读确认，只改工程图自身，
    不改源零件；模板若换字段名，unresolvedFields 会明确暴露。
    """
    values: dict[str, str] = {}
    if name not in (None, ""):
        values["名称"] = str(name)
    if code not in (None, ""):
        values["代号"] = str(code)
    if material not in (None, ""):
        mat = str(material).strip()
        values["材料"] = mat if mat.startswith("材质") else "材质 %s" % mat

    notes = _drawing_sheet_notes(drw)
    if not notes:
        return {
            "available": False,
            "values": values,
            "changed": [],
            "already": [],
            "unresolvedFields": sorted(values),
            "verified": False,
            "note": "当前图纸/模板没有可读取的标题栏注释（GetFirstView().GetNotes 为空）",
        }

    targets: list[tuple[str, str, str, str]] = []  # noteName, field, old, new
    unchanged: list[dict[str, Any]] = []
    for n in notes:
        rec = _note_record(n)
        field = _title_field_of_note(rec["text"], rec["propertyLink"])
        if not field or field not in values:
            continue
        new_text = values[field]
        if rec["text"] == new_text:
            unchanged.append({"note": rec["name"], "field": field,
                              "text": rec["text"]})
            targets.append((rec["name"], field, rec["text"], new_text))
            continue
        try:
            n.SetText(new_text)
            targets.append((rec["name"], field, rec["text"], new_text))
        except Exception as exc:  # noqa: BLE001
            targets.append((rec["name"], field, rec["text"],
                            "__ERROR__:%s: %s" % (type(exc).__name__, str(exc)[:120])))

    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    after_by_name: dict[str, dict[str, Any]] = {}
    for n in _drawing_sheet_notes(drw):
        rec = _note_record(n)
        if rec["name"]:
            after_by_name[rec["name"]] = rec

    changed: list[dict[str, Any]] = []
    matched_fields: set[str] = set()
    for note_name, field, old, new in targets:
        after = after_by_name.get(note_name, {}).get("text", "")
        ok = (after == new and not new.startswith("__ERROR__"))
        if ok:
            matched_fields.add(field)
        changed.append({
            "note": note_name, "field": field, "before": old,
            "value": new, "after": after, "ok": ok,
        })

    unresolved = sorted(f for f in values if f not in matched_fields)
    verified = bool(values) and not unresolved
    return {
        "available": True,
        "values": values,
        "changed": changed,
        "already": unchanged,
        "matchedFields": sorted(matched_fields),
        "unresolvedFields": unresolved,
        "verified": verified,
    }


def drawing_link_title(drw, name: str | None = None, code: str | None = None,
                       material: str | None = None, model_path: str | None = None,
                       sw=None, write_model: bool = True) -> dict[str, Any]:
    """写标题栏「名称/代号/材料」并确保图面显示生效。

    先写图纸级自定义属性（兼容旧行为）；模型已打开且 write_model=True 时同步
    模型级属性（drawing op 默认不写，避免参考零件变脏后保存工程图触发
    「必须保存零部件文档」模态框）。gb_a2/gb_a4 模板实际显示的是
    ``$PRPSHEET`` 链接注释，因此再直接改写对应 INote 并回读确认
    （见 drawing_title_notes）。返回值 notes.verified 是“图面确实生效”的
    判据，不再只看 Add3 返回。
    """
    mapping = {"名称": name, "代号": code, "材料": material}
    dcpm = drw.Extension.CustomPropertyManager("")
    drawing_written = _set_custom_properties(dcpm, mapping)

    model_written: dict[str, str] = {}
    model_open = False
    if sw is not None and write_model:
        model_doc = _find_open_model(sw, model_path)
        if model_doc is not None:
            model_open = True
            try:
                mcpm = model_doc.Extension.CustomPropertyManager("")
                model_written = _set_custom_properties(mcpm, mapping)
            except Exception as exc:  # noqa: BLE001
                model_written = {"error": f"{type(exc).__name__}: {str(exc)[:100]}"}

    notes = drawing_title_notes(drw, name=name, code=code, material=material)
    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass
    return {
        "drawing": drawing_written,
        "model": model_written,
        "modelOpen": model_open,
        "notes": notes,
        "verified": bool(notes.get("verified")) if mapping_has_value(mapping) else True,
    }


def mapping_has_value(mapping: dict[str, Any]) -> bool:
    return any(v is not None and str(v) != "" for v in mapping.values())


def mark_model_dimensions_for_drawing(model_doc) -> dict[str, int]:
    """遍历模型全部特征的 DisplayDimension，把未标记的尺寸置为「用于工程图」。

    MarkedForDrawing 在 IDisplayDimension 上（IDimension 没有该属性）。
    已标记的不动；返回扫描/新标记/原本已标记计数。
    """
    scanned = marked = already = 0
    for _name, _type, feat in tree_items(model_doc):
        dd = None
        try:
            dd = _value(feat, "GetFirstDisplayDimension")
        except Exception:  # noqa: BLE001
            dd = None
        while dd is not None:
            scanned += 1
            try:
                if bool(_value(dd, "MarkedForDrawing")):
                    already += 1
                else:
                    dd.MarkedForDrawing = True
                    marked += 1
            except Exception:  # noqa: BLE001
                pass
            try:
                dd = _value(dd, "GetNext3")
            except Exception:  # noqa: BLE001
                dd = None
    return {"scanned": scanned, "marked": marked, "already": already}


def sketch_dimension_circles(doc, sketch_name: str,
                              expected_dia_mm: float | None = None) -> dict[str, Any]:
    """给草图里的圆补直径驱动尺寸（AutoDimension2 全实体自动标注）。

    背景：hole_std 用 CreateCircle 按圆心+圆周点画圆，几何完全定义但没有
    直径驱动尺寸，工程图「模型项目」因此导不出 Ø6.6/Ø11。本机 AddDimension2
    在无 GUI 自动化下会返回 None/死锁，而 AutoDimension2 对纯圆草图实测
    rv=0、约 0.03s 生成直径（2026-12-11 p12）。同一草图内多个等径圆，SW 只
    生成一个直径尺寸（自动去重）。

    expected_dia_mm 给定时，只把数值匹配（±0.05）的新增尺寸计为直径并置
    MarkedForDrawing；不给则把所有新增尺寸都当直径（孔草图只有圆）。
    """
    _require_part(doc, "草图标注")
    entry_title = doc_title(doc)
    _activate_doc(doc, entry_title)

    profiles = [(n, f) for n, t, f in tree_items(doc) if t == "ProfileFeature"]
    hit = [f for n, f in profiles if n == sketch_name]
    if not hit:
        hit = [f for n, f in profiles if sketch_name in n]
    if not hit:
        raise SwError("NOT_FOUND：找不到草图 %r，现有 %s"
                      % (sketch_name, [n for n, _ in profiles]))
    feat = hit[0]
    real_name = next((n for n, f in profiles if f is feat), sketch_name)

    def _sketch_dim_names():
        names: set[str] = set()
        try:
            dd = _value(feat, "GetFirstDisplayDimension")
            while dd is not None:
                try:
                    dim = _value(dd, "GetDimension2", 0)
                    if dim is not None:
                        names.add(str(dim.FullName))
                except Exception:  # noqa: BLE001
                    pass
                dd = _value(dd, "GetNext3")
        except Exception:  # noqa: BLE001
            pass
        return names

    before = _sketch_dim_names()

    sm = _value(doc, "SketchManager")
    _clear_selection(doc)
    try:
        feat.Select2(False, 0)
    except Exception:  # noqa: BLE001
        pass
    autodim_err = None
    try:
        _value(sm, "InsertSketch", True)  # 选中草图后进入编辑
    except Exception as exc:  # noqa: BLE001
        raise SwError("COM_ERROR：进入草图 %s 失败：%s" % (real_name, exc))
    sk = _value(sm, "ActiveSketch")
    rv = None
    if sk is not None:
        try:
            rv = int(_value(sk, "AutoDimension2", 1, 1, -1, 1, -1))
        except Exception as exc:  # noqa: BLE001
            autodim_err = str(exc)[:150]
    else:
        autodim_err = "ActiveSketch=None"
    try:
        _value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    try:
        _value(sm, "InsertSketch", True)  # 退出草图
    except Exception:  # noqa: BLE001
        pass

    _activate_doc(doc, entry_title)
    all_dims: list[dict[str, Any]] = []
    dd = None
    try:
        dd = _value(feat, "GetFirstDisplayDimension")
    except Exception:  # noqa: BLE001
        dd = None
    while dd is not None:
        try:
            dim = _value(dd, "GetDimension2", 0)
            if dim is not None:
                fn = str(dim.FullName)
                val = round(float(dim.SystemValue) * 1000.0, 3)
                is_new = fn not in before
                match = expected_dia_mm is None or \
                    abs(val - float(expected_dia_mm)) <= 0.05
                if is_new and match:
                    try:
                        dd.MarkedForDrawing = True
                    except Exception:  # noqa: BLE001
                        pass
                all_dims.append({
                    "name": fn, "value_mm": val,
                    "marked": bool(_value(dd, "MarkedForDrawing")),
                    "new": is_new, "matched": match,
                })
        except Exception:  # noqa: BLE001
            pass
        try:
            dd = _value(dd, "GetNext3")
        except Exception:  # noqa: BLE001
            dd = None

    matched = [d for d in all_dims if d.get("matched", True)]
    created = [d for d in matched if d["new"]]
    return {
        "ok": bool(matched),
        "sketch": real_name,
        "return_code": rv,
        "expected_dia_mm": expected_dia_mm,
        "created": created,
        "existing": [d for d in matched if not d["new"]],
        "all_dims": all_dims,
        "error": None if (rv == 0 or matched) else autodim_err,
    }


def drawing_collect_dimension_values(drw) -> list[dict[str, Any]]:
    """遍历图纸所有视图的显示尺寸，返回 [{view,name,value_mm,marked}]。

    用于金样本断言「孔径确实进了工程图」——比 PDF 文本提取可靠（直径符号
    在 PDF 字体子集里可能是私有码，数字本身一般可提取）。

    2026-12-11 实测：IView.GetFirstDisplayDimension 链在本机对多数视图返回空，
    必须用 GetDisplayDimensionCount + GetDisplayDimensions() 数组（剖面视图
    也能拿到）；数组取不到时再退回 FirstDisplayDimension 链。
    """
    out: list[dict[str, Any]] = []

    def _emit(vname, dd):
        try:
            dim = _value(dd, "GetDimension2", 0)
            if dim is None:
                return
            out.append({
                "view": vname,
                "name": str(dim.FullName),
                "value_mm": round(float(dim.SystemValue) * 1000.0, 3),
                "marked": bool(_value(dd, "MarkedForDrawing")),
            })
        except Exception:  # noqa: BLE001
            pass

    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            cnt = 0
            try:
                cnt = int(_value(vw, "GetDisplayDimensionCount"))
            except Exception:  # noqa: BLE001
                cnt = 0
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None and cnt > 0:
                try:
                    dds = vw.IGetDisplayDimensions(cnt)
                except Exception:  # noqa: BLE001
                    dds = None
            if dds:
                for dd in dds:
                    _emit(vname, dd)
            else:
                dd = None
                try:
                    dd = _value(vw, "GetFirstDisplayDimension")
                except Exception:  # noqa: BLE001
                    dd = None
                while dd is not None:
                    _emit(vname, dd)
                    try:
                        dd = _value(dd, "GetNext3")
                    except Exception:  # noqa: BLE001
                        dd = None
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def drawing_normalize_diameter_symbols(drw, font_name: str = "Arial") -> dict[str, Any]:
    """把直径/半径尺寸前缀里的字面 ``<MOD-DIAM>`` / ``<MOD-RADIUS>`` 换成真实符号。

    实机根因（2026-12-11 p18/p20）：本机 AutoDimension2 给圆生成的是**线性尺寸 +
    字面前缀 token**（IDimension.GetType=0，并非真正的直径尺寸），SW 显示与 PDF
    导出都不解析 ``<MOD-DIAM>``，原样画出一串 ASCII。前缀是普通文本，用
    ``IDisplayDimension.SetText(1, "Ø")`` 替换即可，数值由主尺寸自动追加。

    只对命中的尺寸局部应用字体（默认 Arial，U+00D8 映射可靠、PDF 嵌入正常），
    **不写文档全局尺寸字体**，避免标题栏/其他尺寸被连带改字体（p19 全局改仿宋
    曾导致 PyMuPDF 渲染缺字）。替换后重建一次。
    """
    tf = None
    if font_name:
        try:
            tf = drw.Extension.GetUserPreferenceTextFormat(1, 0)
            tf.TypeFaceName = font_name
        except Exception:  # noqa: BLE001
            tf = None

    fixed: list[dict[str, Any]] = []
    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return {"count": 0, "fixed": [], "font": font_name, "error": "no view"}

    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            cnt = 0
            try:
                cnt = int(_value(vw, "GetDisplayDimensionCount"))
            except Exception:  # noqa: BLE001
                cnt = 0
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None and cnt > 0:
                try:
                    dds = vw.IGetDisplayDimensions(cnt)
                except Exception:  # noqa: BLE001
                    dds = None
            for dd in (dds or []):
                try:
                    prefix = _value(dd, "GetText", 1) or ""
                    if "<MOD-DIAM>" not in prefix and "<MOD-RADIUS>" not in prefix:
                        continue
                    dim = _value(dd, "GetDimension2", 0)
                    val = round(float(dim.SystemValue) * 1000.0, 3) if dim else None
                    new_prefix = (prefix
                                 .replace("<MOD-DIAM>", "Ø")
                                 .replace("<MOD-RADIUS>", "R"))
                    dd.SetText(1, new_prefix)
                    if tf is not None:
                        try:
                            dd.SetTextFormat(0, tf)
                        except Exception:  # noqa: BLE001
                            pass
                    fixed.append({"view": vname, "value_mm": val,
                                  "old": prefix, "new": new_prefix})
                except Exception:  # noqa: BLE001
                    pass
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break

    try:
        _value(drw, "EditRebuild3")
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    return {"count": len(fixed), "fixed": fixed, "font": font_name}


def _model_hole_diameter_counts(model_doc, tol: float = 0.01) -> dict[float, int]:
    """数模型里圆柱面（孔壁）按直径分组的数量，返回 {dia_mm: count}。

    本机实测（2026-12-12，work\\probe_c_model_holes.py 读 G20 件）：
    ``Surface.CylinderParams[6]`` 是半径，**单位 m**，×1000 得 mm 半径、×2 得直径；
    G20 板上 3×Ø6.6 + 2×Ø10 通孔精确数成 {6.6:3, 10.0:2}。
    局限：外圆柱凸台同径也会被计入——本功能面向"工程图上的孔标注"，N 取
    max(图面条数, 模型孔数)，故模型漏数时退回图面口径，不会比现状更差。
    取不到面/参数时返回 {}（调用方按图面条数兜底）。
    """
    counts: dict[float, int] = {}
    if model_doc is None:
        return counts
    try:
        bodies = _value(model_doc, "GetBodies2", 0, True) or []
    except Exception:  # noqa: BLE001
        return counts
    for body in bodies:
        try:
            faces = _value(body, "GetFaces") or []
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            try:
                surf = _value(face, "GetSurface")
                if surf is None or not _value(surf, "IsCylinder"):
                    continue
                params = list(_value(surf, "CylinderParams"))
                dia = round(float(params[6]) * 1000.0 * 2.0, 3)
                if dia <= 0:
                    continue
                hit = next((k for k in counts if abs(k - dia) <= tol), None)
                key = hit if hit is not None else dia
                counts[key] = counts.get(key, 0) + 1
            except Exception:  # noqa: BLE001
                continue
    return counts


def _display_dim_counts_by_dia(drw, tol: float = 0.01) -> list[dict[str, Any]]:
    """遍历图纸全部视图显示尺寸，按直径（mm）分组计数，返回 [{dia,count}] 按 dia 升序。"""
    vals: list[float] = []
    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return []
    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            for dd in (dds or []):
                try:
                    dim = _value(dd, "GetDimension2", 0)
                    if dim is not None:
                        vals.append(round(float(dim.SystemValue) * 1000.0, 3))
                except Exception:  # noqa: BLE001
                    pass
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    out: list[dict[str, Any]] = []
    for v in vals:
        if v <= 0:
            continue
        hit = next((o for o in out if abs(o["dia"] - v) <= tol), None)
        if hit is None:
            out.append({"dia": v, "count": 1})
        else:
            hit["count"] += 1
    out.sort(key=lambda o: o["dia"])
    return out


def drawing_merge_diameter_annotations(drw, dia_tolerance_mm: float = 0.01,
                                        model_doc=None) -> dict[str, Any]:
    """同视图内同直径孔只留 1 条标注，前缀写成「N×Ø」（如 3×Ø6.6）。

    实机取证（2026-12-12，work\\probe_c_p1_p2_p3.py 与 probe_c_delete*.py）：
      - ``InsertModelAnnotations4`` 的 ``eliminateDuplicates`` 只去同一次插入的重复，
        不同草图里的同径圆仍各导 1 条（3 个 Ø6.6 出 3 条），加工图不规范。
      - ``IDisplayDimension`` 没有 Delete/Select2；删冗余必须走
        ``dd.GetAnnotation().Select2(True, 0)`` 再 ``drw.EditDelete()``。
      - ``dd.Visible`` 与 ``ann.Visible=False`` 都不影响 PDF 输出，不能当删除用。
      - 保留条用 ``IDisplayDimension.SetText(1, "N×Ø")`` 改前缀，数值由主尺寸自动追加。

    只动 annotate 已导入的显示尺寸：不重导、不改 types / eliminateDuplicates、不碰几何。
    默认由 ``ops_drawing.drawing_annotate`` 的 ``mergeSameDia=false`` 关闭，保证旧用例零变化。

    回包字段：groups 每组带 ``nSource``（"drawing"=N 取图面条数 / "model"=图面
    仅 1 条时由模型同径数补回）、``drawingCount``、``modelCount`` 各自保留；
    ``verified`` 三态——无可合并项且无错误为 None（并置 ``skipped=true``）、
    合并且重建后每径恰 1 条为 True、有错误或条数不为 1 为 False。
    """
    out: dict[str, Any] = {
        "enabled": True, "groups": [], "removed": 0, "added": 0, "leader": False,
        "after": [], "verified": None, "skipped": False, "errors": [],
    }
    tol = max(0.0, float(dia_tolerance_mm))
    model_hole_counts = _model_hole_diameter_counts(model_doc, tol)

    # 遍历全部视图的显示尺寸（与 drawing_normalize_diameter_symbols 同口径）
    found: list[tuple[str, Any, float]] = []
    vw = None
    try:
        vw = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    while vw is not None:
        vname = ""
        try:
            vname = str(_value(vw, "Name") or "")
        except Exception:  # noqa: BLE001
            pass
        if vname and not vname.startswith("图纸"):
            dds = None
            try:
                cnt = int(_value(vw, "GetDisplayDimensionCount"))
            except Exception:  # noqa: BLE001
                cnt = 0
            try:
                dds = _value(vw, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None and cnt > 0:
                try:
                    dds = vw.IGetDisplayDimensions(cnt)
                except Exception:  # noqa: BLE001
                    dds = None
            for dd in (dds or []):
                try:
                    dim = _value(dd, "GetDimension2", 0)
                    if dim is None:
                        continue
                    val = round(float(dim.SystemValue) * 1000.0, 3)
                    if val > 0:
                        found.append((vname, dd, val))
                except Exception:  # noqa: BLE001
                    pass
        try:
            vw = _value(vw, "GetNextView")
        except Exception:  # noqa: BLE001
            break

    # 按直径分组（容差内归一组），只处理 count>=2 的组
    buckets: list[dict[str, Any]] = []
    for vname, dd, dia in found:
        hit = None
        for b in buckets:
            if abs(b["dia"] - dia) <= tol:
                hit = b
                break
        if hit is None:
            buckets.append({"dia": dia, "items": [(vname, dd)]})
        else:
            hit["items"].append((vname, dd))
    buckets.sort(key=lambda b: b["dia"])

    for b in buckets:
        items = b["items"]
        dia = b["dia"]
        # N 取数口径（2026-12-12 修订）：图面优先——图面上同径有几条标注就
        # 说明用户想合并几条，绝不因模型里还有同径凸台/轴而放大 N。
        #   图面 >=2 条：n=图面条数，完全不看模型数（G21 孔 vs 凸台反例）；
        #   图面 ==1 条：n=max(1, 模型同径数)，仅此情形靠模型补回被 SW 自动
        #               去重吞掉的数量信息（同一草图多圆/阵列孔裸 Ø）；
        #   图面 ==0 条：不处理。
        # nSource 记录本次 N 的来源，便于回包核对，不再只看 count。
        drawing_count = len(items)
        model_count = model_hole_counts.get(
            next((c for c in model_hole_counts if abs(c - dia) <= tol), None), 0)
        if drawing_count >= 2:
            n, n_source = drawing_count, "drawing"
        elif drawing_count == 1:
            n, n_source = max(1, model_count), "model"
        else:
            continue
        if n < 2:
            # 图面 1 条且模型也数不到第二条：裸 Ø 无需加前缀，也不算合并组
            continue
        text = "%d×Ø%g" % (n, dia)
        out["groups"].append({
            "dia": dia, "count": n,
            "drawingCount": drawing_count, "modelCount": model_count,
            "nSource": n_source, "text": text,
        })
        # 冗余条：GetAnnotation().Select2 + EditDelete（只留第一条）；
        # 删除失败必须进 errors，不能静默吞掉——否则回包 groups 说已合并、
        # 图上却仍是 N 条，调用方被误导。
        if len(items) >= 2:
            for _, dd in items[1:]:
                label = ""
                try:
                    label = str(_value(dd, "Name") or "")
                except Exception:  # noqa: BLE001
                    pass
                try:
                    ann = _value(dd, "GetAnnotation")
                    if ann is None:
                        out.setdefault("errors", []).append(
                            "dia %g: 冗余标注无 Annotation，无法删除" % dia)
                        continue
                    try:
                        _value(drw, "ClearSelection2", True)
                    except Exception:  # noqa: BLE001
                        pass
                    if bool(ann.Select2(True, 0)):
                        try:
                            _value(drw, "EditDelete")
                            out["removed"] += 1
                        except Exception as exc:  # noqa: BLE001
                            out["errors"].append("dia %g: EditDelete 失败: %s" % (
                                dia, str(exc)[:120]))
                    else:
                        out["errors"].append(
                            "dia %g: 冗余标注 Select2 失败（label=%s）" % (dia, label))
                except Exception as exc:  # noqa: BLE001
                    out["errors"].append("dia %g: 删除异常: %s" % (
                        dia, str(exc)[:120]))
        # 保留条改前缀（n>=2 才加，裸 Ø 保持不变）
        if n >= 2:
            try:
                items[0][1].SetText(1, "%d×Ø" % n)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append("dia %g: SetText 失败: %s" % (
                    dia, str(exc)[:120]))

    try:
        _value(drw, "EditRebuild3")
        _value(drw, "GraphicsRedraw2")
    except Exception as exc:  # noqa: BLE001
        out["errors"].append("rebuild 失败: %s" % str(exc)[:120])

    # 删除/重建后重新数一遍全图显示尺寸——断言不能只查 groups，否则
    # EditDelete 静默失败时回包仍写 count:3，图上却还是 3 条。
    after = _display_dim_counts_by_dia(drw, tol)
    out["after"] = after
    expected = {g["dia"]: 1 for g in out["groups"]}
    # verified 三态：无可合并项且无错误 → None + skipped=true（单孔零件不
    # 该显示成 false 像坏了）；有合并且全部验过 → true；有错误或重建后
    # 条数不为 1 → false。
    if not out["groups"] and not out["errors"]:
        out["skipped"] = True
        out["verified"] = None
    elif out["errors"] or not all(
            next((a["count"] for a in after if abs(a["dia"] - d) <= tol), 0) == 1
            for d in expected):
        out["verified"] = False
    else:
        out["verified"] = True
    return out


def _view_dimension_count(view) -> int | None:
    try:
        return int(_value(view, "GetDisplayDimensionCount"))
    except Exception:  # noqa: BLE001
        return None


def drawing_import_dimensions(drw, view_name: str | None = None,
                              all_views: bool = True, types: int = 32768,
                              eliminate_duplicates: bool = True,
                              model_doc=None, mark_model: bool = False) -> dict[str, Any]:
    """把模型尺寸导入工程图（对应界面「模型项目」）。

    view_name 给定时先选中并激活该视图（AllViews=True 时仍以它为入口）；
    types 默认 32768=仅已标记为工程图的尺寸。mark_model=True 时先批量补标记。
    返回插入注解数与各视图尺寸数。
    """
    mark_info = None
    if mark_model and model_doc is not None:
        mark_info = mark_model_dimensions_for_drawing(model_doc)

    if view_name:
        drw.ClearSelection2(True)
        drw.Extension.SelectByID2(
            str(view_name), "DRAWINGVIEW", 0.0, 0.0, 0.0,
            False, 0, empty_dispatch(), 0)
        drw.ActivateView(str(view_name))

    drw.ClearSelection2(True)
    annots = drw.InsertModelAnnotations4(
        0, int(types), bool(all_views), bool(eliminate_duplicates),
        False, False, False, False)

    inserted = 0
    if annots is not None:
        try:
            inserted = len(annots)
        except Exception:  # noqa: BLE001
            inserted = 1

    per_view: list[dict[str, Any]] = []
    vv = _value(drw, "GetFirstView")
    guard = 0
    while vv is not None and guard < 200:
        guard += 1
        nm = str(_value(vv, "Name") or "")
        if nm and not nm.startswith("图纸"):
            per_view.append({"name": nm, "dimensions": _view_dimension_count(vv)})
        try:
            vv = _value(vv, "GetNextView")
        except Exception:  # noqa: BLE001
            break

    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    return {
        "inserted": inserted,
        "types": int(types),
        "allViews": bool(all_views),
        "duplicatesEliminated": bool(eliminate_duplicates),
        "entryView": view_name,
        "perView": per_view,
        "markModel": mark_info,
    }


def _normalize_line_mm(line) -> tuple[tuple[float, float], tuple[float, float]]:
    """接受 [[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]，返回两个端点（mm）。"""
    if len(line) == 2 and isinstance(line[0], (list, tuple)):
        (x1, y1), (x2, y2) = line
    elif len(line) == 4:
        x1, y1, x2, y2 = line
    else:
        raise SwError("BAD_REQUEST：line 必须是 [[x1,y1],[x2,y2]] 或 [x1,y1,x2,y2]")
    return (float(x1), float(y1)), (float(x2), float(y2))


def drawing_create_section(drw, parent_view: str, line_mm, place_mm,
                           label: str = "A", depth_mm: float = 200.0,
                           not_aligned: bool = True, reverse: bool = False,
                           auto_hatch: bool = True) -> dict[str, Any]:
    """在父视图上画剖切线并生成剖视图。

    parent_view：父视图名（如「工程图视图1」），会先激活。
    line_mm：剖切线两端，**父视图模型坐标**（前视即 XY，单位 mm）。
    place_mm：剖视图中心在图纸上的坐标 [x,y]（mm）；not_aligned=True 时生效。
    depth_mm：沿剖切方向的贯穿深度（mm），必须大于模型该方向尺寸，传 0 会空剖。
    not_aligned：True=自由放置（swCreateSectionView_NotAligned=1）；False=对齐投影。
    reverse：翻转剖切方向（Options 加 ChangeDirection=4）。
    """
    (x1, y1), (x2, y2) = _normalize_line_mm(line_mm)
    px, py = float(place_mm[0]), float(place_mm[1])

    before = {v["name"] for v in _drawing_views(drw)}

    drw.ActivateView(str(parent_view))
    drw.ClearSelection2(True)
    skm = drw.SketchManager
    seg = skm.CreateLine(x1 * MM, y1 * MM, 0.0, x2 * MM, y2 * MM, 0.0)
    if seg is None:
        raise SwError("SECTION_LINE_FAILED：剖切线没画出来（检查坐标是否在父视图模型范围内）")
    try:
        seg.Select2(False, 0)
    except Exception:  # noqa: BLE001
        pass

    options = (1 if not_aligned else 0) | (4 if reverse else 0)
    sec = drw.CreateSectionViewAt5(
        px * MM, py * MM, 0.0, str(label), int(options), None, float(depth_mm) * MM)
    if sec is None:
        raise SwError(
            "SECTION_VIEW_FAILED：CreateSectionViewAt5 返回空（剖切线未被识别/深度不足/"
            "放置点冲突）。可尝试加大 depth_mm、换 not_aligned=true、或翻转 reverse。")

    section_info: dict[str, Any] = {}
    try:
        ds = _value(sec, "GetSection")
        if ds is not None:
            for meth, args in (
                ("SetAutoHatch", (bool(auto_hatch),)),
                ("SetPartialSection", (False,)),
                ("SetReversedCutDirection", (bool(reverse),)),
            ):
                try:
                    getattr(ds, meth)(*args)
                except Exception:  # noqa: BLE001
                    pass
            try:
                section_info["label"] = str(_value(ds, "GetLabel"))
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass

    try:
        _value(drw, "EditRebuild3")
    except Exception:  # noqa: BLE001
        pass
    try:
        drw.GraphicsRedraw2()
    except Exception:  # noqa: BLE001
        pass

    name = str(_value(sec, "Name") or "")
    pos = outline = None
    for v in _drawing_views(drw):
        if v["name"] == name:
            pos, outline = v.get("positionMm"), v.get("outlineMm")
            break
    after = [v for v in _drawing_views(drw) if v["name"] not in before]

    return {
        "name": name,
        "label": section_info.get("label", str(label)),
        "positionMm": pos,
        "outlineMm": outline,
        "depthMm": float(depth_mm),
        "options": int(options),
        "reverse": bool(reverse),
        "newViews": after,
    }


# ---------------------------------------------------------------- 自定义属性
# 2026-12-13 探针定案（work\probe_props_api*.py）：
#   · Get6 的 ValOut/ResolvedValOut 必须是 VT_BYREF|VT_BSTR；传 VT_VARIANT 一律
#     DISP_E_TYPEMISMATCH(-2147352571)。GetAll 正好相反，必须 VT_VARIANT|VT_BYREF。
#   · 本机两种绑定并存：ActiveDoc/NewDocument 给的是动态包装（要四个 byref VARIANT），
#     OpenDoc6 给的是 gen_py 早期绑定（要 plain ""，返回 5 元组）。读属性两种都得兜。
#   · 带引号的 `"SW-Mass@x.SLDPRT"` 才会求值；裸表达式 ResolvedValOut 只是把表达式
#     再抄一遍，wasResolved 还照返 True —— 判求值只能比 value != resolved。
#   · Add3 返回 0=成功（含覆盖）/1=值型或类型不符/2=已存在且 overwrite=0 未覆盖，
#     全程不抛异常；Delete2 返回 0=删掉/1=不存在。

PROP_TYPE_TEXT = 30
PROP_TYPE_NUMBER = 3
PROP_TYPE_DOUBLE = 5
PROP_TYPE_DATE = 64
PROP_TYPE_YESNO = 11
PROP_REPLACE = 1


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


def custom_props_manager(doc, config: str = ""):
    """取 CustomPropertyManager。config="" 是全局（自定义），给配置名就是配置特定。"""
    return _value(doc.Extension, "CustomPropertyManager", str(config or ""))


def custom_props_list(cpm) -> list[dict[str, Any]]:
    """枚举全部属性 [{name, type, value}]。value 是**原始存储值**，永不求值。"""
    try:
        names, types, values = _byref_variant(), _byref_variant(), _byref_variant()
        cpm.GetAll(names, types, values)
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_READ_FAILED：枚举自定义属性失败（%s）" % exc) from exc
    ns = list(names.value or ())
    ts = list(types.value or ())
    vs = list(values.value or ())
    return [
        {
            "name": str(name),
            "type": (ts[i] if i < len(ts) else None),
            "value": ("" if i >= len(vs) or vs[i] is None else str(vs[i])),
        }
        for i, name in enumerate(ns)
    ]


def custom_prop_get(cpm, name: str, use_cached: bool = False) -> dict[str, Any]:
    """读单条属性，同时拿原始值与求值结果。

    返回 {code, found, value, resolved, wasResolved, linkTo}；code 为本机实测语义：
    2=找到、1=没找到。wasResolved 不可靠（裸表达式也返 True），调用方不要拿它判求值。
    """
    name = str(name)
    errors: list[str] = []

    def _pack(code, val, res, was, link):
        code_n = int(code) if isinstance(code, (int, bool)) else None
        return {
            "code": code_n,
            "found": (code_n == 2) if code_n is not None else bool(val or res),
            "value": "" if val is None else str(val),
            "resolved": "" if res is None else str(res),
            "wasResolved": bool(was),
            "linkTo": bool(link),
        }

    try:  # ① 动态包装
        val, res, was, link = _byref_bstr(), _byref_bstr(), _byref_bool(), _byref_bool()
        code = cpm.Get6(name, bool(use_cached), val, res, was, link)
        return _pack(code, val.value, res.value, was.value, link.value)
    except Exception as exc:  # noqa: BLE001
        errors.append("dynamic=%s: %s" % (type(exc).__name__, str(exc)[:80]))

    try:  # ② gen_py 早期绑定
        raw = cpm.Get6(name, bool(use_cached), "", "", False, False)
        if isinstance(raw, (list, tuple)) and len(raw) >= 5:
            return _pack(raw[0], raw[1], raw[2], raw[3], raw[4])
        errors.append("early=返回不是 5 元组：%r" % (raw,))
    except Exception as exc:  # noqa: BLE001
        errors.append("early=%s: %s" % (type(exc).__name__, str(exc)[:80]))

    raise SwError("PROP_READ_FAILED：读属性 %s 失败（%s）" % (name, "；".join(errors)))


def custom_prop_add(cpm, name: str, value, ftype: int = PROP_TYPE_TEXT,
                    overwrite: bool = True) -> int:
    """写属性。返回 Add3 的原始码：0 成功 / 1 被拒 / 2 已存在未覆盖。"""
    try:
        code = cpm.Add3(str(name), int(ftype), value,
                        PROP_REPLACE if overwrite else 0)
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_WRITE_FAILED：写属性 %s 异常（%s: %s）"
                      % (name, type(exc).__name__, str(exc)[:120])) from exc
    return int(code) if isinstance(code, (int, bool)) else -1


def custom_prop_delete(cpm, name: str) -> int:
    """删属性。返回 Delete2 原始码：0 删掉 / 1 不存在。"""
    try:
        code = cpm.Delete2(str(name))
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_DELETE_FAILED：删属性 %s 异常（%s: %s）"
                      % (name, type(exc).__name__, str(exc)[:120])) from exc
    return int(code) if isinstance(code, (int, bool)) else -1


def drawing_referenced_model(drw) -> dict[str, Any]:
    """工程图 → 第一个带参考模型的视图所指的零件/装配文档。

    活动文档停在图纸上就能读模型属性，不用切窗口（2026-12-13 实测 31 条属性全部读到）。
    """
    kind = _doc_type(drw)
    if kind != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：model=drawing 只能在工程图上用（当前是%s）"
                      % DOC_TYPE_NAMES.get(kind, "未知"))
    try:
        view = _value(drw, "GetFirstView")
    except Exception as exc:  # noqa: BLE001
        raise SwError("PROP_READ_FAILED：工程图取不到视图链（%s）" % exc) from exc
    guard = 0
    while view is not None and guard < 200:
        guard += 1
        try:
            name = str(_value(view, "Name") or "")
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            try:
                ref = view.ReferencedDocument
            except Exception:  # noqa: BLE001
                ref = None
            if ref is not None:
                return {"doc": ref, "view": name,
                        "path": doc_path(ref), "title": doc_title(ref)}
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    raise SwError("NO_MODEL：图纸里没有带参考模型的视图")


# ══════════════════════════════════════════════════════════════════════════
# 工程图 2D 图纸空间：视图枚举 / 实体拾取 / 建尺寸 / 尺寸清单
# （P0 2026-12-13；调用侧见 ops_drawing 的 drawing_pick / drawing_dimension /
#  drawing_dimensions，MCP 走 sw_op 兜底）
#
# 底座为什么长这样（五条实测，别再重走一遍）：
#   ① 拾取只能用 `IView.GetVisibleEntities2`：首参必须是
#      `VARIANT(VT_DISPATCH, None)`（传 None 直接 DISP_E_TYPEMISMATCH），
#      一次 36 边 167ms / 67 边 518ms。之前的网格 `SelectByID2` 盲扫
#      11ms/点且大半不中，736 点跑 6 分钟都没完 —— 彻底弃用。
#   ② 它返回**模型空间** 3D 坐标；图纸落位要过 `IView.ModelToViewTransform`，
#      否则和 `Add*Dimension2` / `GetOutline` 的图纸坐标差一个平移量。
#   ③ `IView.GetFirstDisplayDimension` / `GetNext3/4/5` / `Annotation.GetNext3`
#      在本机全 MISSING，只有 `GetDisplayDimensions()` 数组 +
#      `GetDisplayDimensionCount` 可靠。
#   ④ `GetFirstView()` 第一张就是图纸本身（`Type==1` swDrawingSheet），
#      图纸草图里标的尺寸挂在它身上 —— 只遍历模型视图会漏
#      （drawing_collect_dimension_values 的老口径就是那样跳掉的）。
#   ⑤ 端点解析 `IEdge.GetStartVertex → IVertex.GetPoint` ≈121ms/条 → 必须懒解析：
#      先拿句柄与类型，只对候选边解坐标。
#
# 枚举真值全部来自反射 `SolidWorks.Interop.swconst.dll`（禁止凭印象写硬编码）。

VIEW_TYPE_SHEET = 1                      # swDrawingViewTypes_e.swDrawingSheet
VIEW_TYPE_NAMES = {1: "sheet", 2: "section", 3: "detail", 4: "projected",
                   5: "auxiliary", 6: "standard", 7: "named", 8: "relative",
                   9: "detached", 10: "alternate"}

SW_SEL_EDGES = 1                         # swSelectType_e
SW_SEL_FACES = 2
SW_SEL_VERTICES = 3
SW_SEL_SKETCHSEGS = 10
SW_SEL_DIMENSIONS = 14

DWG_VISIBLE_TYPES = {"EDGE": SW_SEL_EDGES, "FACE": SW_SEL_FACES,
                     "VERTEX": SW_SEL_VERTICES, "SKETCHSEG": SW_SEL_SKETCHSEGS}
DWG_DIM_MAKERS = {"auto": "AddDimension2", "horizontal": "AddHorizontalDimension2",
                  "vertical": "AddVerticalDimension2",
                  "diameter": "AddDiameterDimension2", "radius": "AddRadialDimension2"}
PREF_INPUT_DIM_ON_CREATE = 10            # swUserPreferenceToggle_e.swInputDimValOnCreate


def _dwg_log(msg: str) -> None:
    """best-effort 日志（sw_com 里没有统一 log；宿主注入了同名函数就用它）。"""
    fn = globals().get("log")
    if callable(fn):
        try:
            fn(msg)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        print("[dwg] %s" % msg, file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass


def _xyz_mm(p, div: float = MM) -> tuple[float, float, float]:
    """点 → mm 三元组。`GetPoint` / `GetPosition` 返回米制 [x, y, z] 或 MathPoint。"""
    vals = None
    if isinstance(p, (tuple, list)):
        vals = list(p)
    elif p is not None:
        for names in (("X", "Y", "Z"), ("x", "y", "z")):
            try:
                vals = [getattr(p, n) for n in names]
                break
            except Exception:  # noqa: BLE001
                vals = None
        if vals is None:
            try:
                vals = list(_value(p, "ArrayData"))[:3]
            except Exception:  # noqa: BLE001
                vals = None
    if not vals:
        return (0.0, 0.0, 0.0)
    out = []
    for i in range(3):
        try:
            out.append(float(vals[i]) / float(div))
        except Exception:  # noqa: BLE001
            out.append(0.0)
    return (out[0], out[1], out[2])


def _view_transform(view):
    """`IView.ModelToViewTransform.ArrayData` → 16 个 double；取不到返回 None。

    本机实测可读，返回行主序 4×4；比例已含在 m0..m10 里，平移 m12..m14 单位是米。
    """
    try:
        mt = _value(view, "ModelToViewTransform")
        if mt is None:
            return None
        arr = [float(v) for v in _value(mt, "ArrayData")]
    except Exception:  # noqa: BLE001
        return None
    return arr if len(arr) >= 15 else None


def _mt_map(data, p_mm):
    """模型 mm → 图纸 mm。

    2026-12-13 G29 实测的 ArrayData 布局（**列主序 3×4 + 比例**，不是行主序 4×4）：
        [0..2]  x 轴向量   [3..5]  y 轴向量   [6..8]  z 轴向量
        [9..11] 平移（米） [12]   比例
    实测样例（前视、1:1、视图点 (75,110)）：[1,0,0, 0,1,0, 0,0,1, 0.075,0.11,-0.005, 1.0, ...]

    早期按行主序（m4/m8 当系数、m12 当平移）读，结果每条边都变成"水平"：
    方向判据全错、坐标整片落到 GetOutline 盒外 —— 这条断言在 G29 里钉死了。
    """
    x, y, z = float(p_mm[0]), float(p_mm[1]), float(p_mm[2])
    return (x * data[0] + y * data[3] + z * data[6] + data[9] * 1000.0,
            x * data[1] + y * data[4] + z * data[7] + data[10] * 1000.0,
            x * data[2] + y * data[5] + z * data[8] + data[11] * 1000.0)


def _view_outline_mm(view):
    """图纸空间包围盒 [xmin, ymin, xmax, ymax]（mm）；`GetOutline` 单位是米。"""
    try:
        raw = _value(view, "GetOutline")
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None
    try:
        vals = [float(v) * 1000.0 for v in list(raw)[:4]]
    except Exception:  # noqa: BLE001
        return None
    if len(vals) < 4:
        return None
    return [round(vals[0], 4), round(vals[1], 4), round(vals[2], 4), round(vals[3], 4)]


def _view_meta(view) -> tuple[str, int]:
    """(视图名, swDrawingViewTypes_e)；读不到就是 ("", 0)。"""
    name, vtype = "", 0
    try:
        name = str(_value(view, "Name") or "")
    except Exception:  # noqa: BLE001
        name = ""
    try:
        vtype = int(_value(view, "Type"))
    except Exception:  # noqa: BLE001
        vtype = 0
    return name, vtype


def drawing_views(drw, include_sheet: bool = True) -> list[dict[str, Any]]:
    """遍历图纸所有视图（从 `GetFirstView` 起，**默认含图纸本身**）。

    2026-12-13 实测：老函数 drawing_collect_dimension_values 用名字前缀
    `not vname.startswith("图纸")` 把图纸过滤掉，于是图纸草图上标的尺寸
    （实测 图纸1 上就有 3 条）永远读不到。这里改用 `IView.Type`
    （1 = swDrawingSheet，反射 DLL 确认）判定，不再靠中文名字猜。
    """
    out: list[dict[str, Any]] = []
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        name, vtype = _view_meta(view)
        kind = "sheet" if vtype == VIEW_TYPE_SHEET else "model"
        rec: dict[str, Any] = {
            "name": name,
            "type": vtype,
            "typeName": VIEW_TYPE_NAMES.get(vtype, "view"),
            "kind": kind,
            "outlineMm": _view_outline_mm(view),
            "centerMm": None,
            "scale": None,
            "dimCount": None,
        }
        try:
            rec["centerMm"] = [round(v, 4) for v in _xyz_mm(_value(view, "Position"))][:2]
        except Exception:  # noqa: BLE001
            pass
        try:
            rec["scale"] = round(float(_value(view, "ScaleDecimal")), 6)
        except Exception:  # noqa: BLE001
            pass
        try:
            rec["dimCount"] = int(_value(view, "GetDisplayDimensionCount"))
        except Exception:  # noqa: BLE001
            pass
        if include_sheet or kind != "sheet":
            out.append(rec)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _view_find(drw, name: str = "", first_model: bool = True):
    """按名取 IView。空名 → 第一个模型视图（没有就退到图纸本身）。

    精确名优先，其次子串（"工程图视图1" vs "工程图视图1-剖面"）。
    一个都对不上抛 VIEW_NOT_FOUND 并把现有视图名列出来。
    """
    views: list[tuple[str, Any]] = []
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        raise SwError("VIEW_NOT_FOUND：这张图纸读不到任何视图")
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        vname, vtype = _view_meta(view)
        views.append((vname, view))
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    if not views:
        raise SwError("VIEW_NOT_FOUND：这张图纸读不到任何视图")
    want = str(name or "").strip()
    if not want:
        if first_model:
            for vname, view in views:
                try:
                    if int(_value(view, "Type")) != VIEW_TYPE_SHEET:
                        return view
                except Exception:  # noqa: BLE001
                    continue
        return views[0][1]
    for vname, view in views:
        if vname == want:
            return view
    for vname, view in views:
        if want and (want in vname or vname in want):
            return view
    raise SwError("VIEW_NOT_FOUND：没有视图 %r（现有 %s）"
                  % (want, [v[0] for v in views]))


def _visible_entities(view, kind: str) -> list:
    """`GetVisibleEntities2(空DISPATCH, type)` 直取可见实体。

    首参固定封装 VT_DISPATCH 空值（见 empty_dispatch）；传 None 会
    DISP_E_TYPEMISMATCH。返回的是**模型空间**实体，坐标要再投影。
    """
    code = DWG_VISIBLE_TYPES.get(str(kind or "").upper())
    if code is None:
        raise SwError("BAD_REQUEST：types 只认 %s（收到 %r）"
                      % ("/".join(DWG_VISIBLE_TYPES), kind))
    try:
        raw = _value(view, "GetVisibleEntities2", empty_dispatch(), code)
    except Exception as exc:  # noqa: BLE001
        raise SwError("PICK_FAILED：GetVisibleEntities2(%s) 失败（%s: %s）"
                      % (kind, type(exc).__name__, str(exc)[:120]))
    if raw is None:
        return []
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    return [e for e in items
            if e is not None and not isinstance(e, (int, float, str, bool))]


def _curve_circle_mm(entity):
    """边是不是圆/弧 → {"radiusMm", "centerMm"}；不是圆返回 None。"""
    try:
        curve = _value(entity, "GetCurve")
    except Exception:  # noqa: BLE001
        return None
    if curve is None:
        return None
    try:
        if not bool(_value(curve, "IsCircle")):
            return None
    except Exception:  # noqa: BLE001
        return None
    params = None
    for key in ("CircleParams", "get_CircleParams"):
        try:
            params = _value(curve, key)
            break
        except Exception:  # noqa: BLE001
            params = None
    if not params:
        return {"radiusMm": None, "centerMm": None}
    try:
        vals = [float(v) for v in list(params)]
    except Exception:  # noqa: BLE001
        return {"radiusMm": None, "centerMm": None}
    # ICurve.CircleParams 布局：center(3) + axis(3) + radius(1)，单位米
    radius = vals[6] * 1000.0 if len(vals) >= 7 else (
        vals[3] * 1000.0 if len(vals) >= 4 else None)
    center = ([round(vals[0] * 1000.0, 4), round(vals[1] * 1000.0, 4),
               round(vals[2] * 1000.0, 4)] if len(vals) >= 3 else None)
    return {"radiusMm": radius, "centerMm": center}


def _entity_geom(entity, xform, scale: float = 1.0) -> dict[str, Any]:
    """IEntity → 图纸几何（端点懒解析；边 ≈121ms/条，顶点几乎免费）。"""
    info: dict[str, Any] = {"entityType": None, "ptsMm": None, "modelPtsMm": None,
                            "lengthMm": None, "dir": None, "circle": False,
                            "radiusMm": None}
    try:
        etype = int(_value(entity, "GetType"))
    except Exception:  # noqa: BLE001
        etype = 0
    info["entityType"] = etype

    def _proj(p):
        return _mt_map(xform, p) if xform else p

    if etype == SW_SEL_VERTICES:
        try:
            p = _xyz_mm(_value(entity, "GetPoint"))
            info["modelPtsMm"] = [[round(v, 4) for v in p]]
            s = _proj(p)
            info["ptsMm"] = [[round(s[0], 4), round(s[1], 4)]]
            info["lengthMm"] = 0.0
        except Exception:  # noqa: BLE001
            pass
        return info

    if etype in (SW_SEL_EDGES, SW_SEL_SKETCHSEGS):
        p1 = p2 = None
        if etype == SW_SEL_EDGES:
            try:
                v1 = _value(entity, "GetStartVertex")
                v2 = _value(entity, "GetEndVertex")
                if v1 is not None:
                    p1 = _xyz_mm(_value(v1, "GetPoint"))
                if v2 is not None:
                    p2 = _xyz_mm(_value(v2, "GetPoint"))
            except Exception:  # noqa: BLE001
                p1 = p2 = None
        else:
            # 草图段：只有 ISketchLine/ISketchArc 才有 GetStartPoint/GetEndPoint
            try:
                p1 = _xyz_mm(_value(entity, "GetStartPoint"))
                p2 = _xyz_mm(_value(entity, "GetEndPoint"))
            except Exception:  # noqa: BLE001
                p1 = p2 = None
        if p1 is not None and p2 is not None:
            a, b = _proj(p1), _proj(p2)
            s1 = [round(a[0], 4), round(a[1], 4)]
            s2 = [round(b[0], 4), round(b[1], 4)]
            info["ptsMm"] = [s1, s2]
            info["modelPtsMm"] = [[round(v, 4) for v in p1], [round(v, 4) for v in p2]]
            dx, dy = s2[0] - s1[0], s2[1] - s1[1]
            info["lengthMm"] = round(math.hypot(dx, dy), 4)
            info["dir"] = "h" if abs(dx) >= abs(dy) else "v"
        circ = _curve_circle_mm(entity)
        if circ:
            info["circle"] = True
            if circ.get("radiusMm") is not None:
                info["radiusMm"] = round(float(circ["radiusMm"]) * float(scale or 1.0), 4)
    return info


def _entity_id(entity):
    """实体句柄（边才有 GetID；拿不到就 None，不编造）。"""
    try:
        return int(_value(entity, "GetID"))
    except Exception:  # noqa: BLE001
        return None


def _seg_dist2d(p, a, b) -> float:
    """点到线段距离（mm，二维）。"""
    px, py = float(p[0]), float(p[1])
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    dx, dy = bx - ax, by - ay
    if abs(dx) < 1e-12 and abs(dy) < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + dx * t), py - (ay + dy * t))


def _inside_outline(pt, outline) -> bool:
    if not outline or not pt:
        return False
    return (outline[0] - 0.05 <= float(pt[0]) <= outline[2] + 0.05
            and outline[1] - 0.05 <= float(pt[1]) <= outline[3] + 0.05)


def drawing_pick(drw, view_name: str = "", types=None, resolve: str = "lazy",
                 resolve_limit: int = 48, near_mm=None, tol_mm: float = 2.0,
                 direction: str = "any", min_length_mm=None,
                 max_length_mm=None) -> dict[str, Any]:
    """拾取视图里的可标注实体（`drawing_pick` 的底座）。

    args:
      view_name: 视图名（空=第一个模型视图）
      types: ["EDGE"] / ["EDGE","VERTEX"] / ["SKETCHSEG"]（type 码来自 swSelectType_e）
      resolve: none（只给句柄）/ lazy（默认，只解前 resolveLimit 条）/ all
      near_mm: [x, y] 图纸 mm；给了就按"点到线段距离"排序并加 nearDistMm
      direction: any / h / v（按图纸方向过滤，需解析坐标）
      min_length_mm / max_length_mm: 按图纸长度过滤

    **筛选类参数会自动升级成 resolve=all**（不解析坐标就无从判断），
    回包里 resolveUpgraded=true 明示，别当成懒解析还这么快。

    返回 {ok, view, viewType, outlineMm, count, types:{EDGE:n}, entities,
          resolved, resolveMs, elapsedMs, insideOutline:"n/total"}
    """
    t0 = time.perf_counter()
    kinds: list[str] = []
    for item in (types or ["EDGE"]):
        key = str(item or "").strip().upper()
        if key not in DWG_VISIBLE_TYPES:
            raise SwError("BAD_REQUEST：types 只认 %s（收到 %r）"
                          % ("/".join(DWG_VISIBLE_TYPES), item))
        if key not in kinds:
            kinds.append(key)

    mode = str(resolve or "lazy").strip().lower()
    if mode not in ("none", "lazy", "all"):
        raise SwError("BAD_REQUEST：resolve 只认 none/lazy/all（收到 %r）" % resolve)

    filtered = bool(
        near_mm is not None
        or str(direction or "any").strip().lower() not in ("any", "")
        or min_length_mm is not None
        or max_length_mm is not None)
    if mode == "none" and filtered:
        raise SwError("BAD_REQUEST：带筛选（near/direction/长度）必须 resolve=lazy/all，"
                      "不给坐标就筛不了")
    upgraded = bool(filtered and mode != "all")
    want_all = bool(mode == "all" or filtered)

    view = _view_find(drw, str(view_name or ""))
    vname, vtype = _view_meta(view)
    outline = _view_outline_mm(view)
    xform = _view_transform(view)
    scale = 1.0
    try:
        scale = float(_value(view, "ScaleDecimal"))
    except Exception:  # noqa: BLE001
        scale = 1.0

    buckets: list[tuple[str, list]] = []
    counts: dict[str, int] = {}
    for kind in kinds:
        ents = _visible_entities(view, kind)
        counts[kind] = len(ents)
        buckets.append((kind, ents))

    budget = max(1, int(resolve_limit or 48))
    rows: list[dict[str, Any]] = []
    resolved = 0
    for kind, ents in buckets:
        for index, ent in enumerate(ents):
            row: dict[str, Any] = {"type": kind, "index": index,
                                   "entityId": _entity_id(ent)}
            if mode != "none" and (want_all or resolved < budget):
                geo = _entity_geom(ent, xform, scale)
                for key in ("entityType", "ptsMm", "modelPtsMm", "lengthMm",
                            "dir", "radiusMm"):
                    if geo.get(key) is not None:
                        row[key] = geo[key]
                if geo.get("circle"):
                    row["circle"] = True
                resolved += 1
            else:
                row["pending"] = True
            rows.append(row)

    # 方向 / 长度 / 邻近过滤：只在有坐标的行上做，未解析的直接丢弃并计数
    dir_key = str(direction or "any").strip().lower()
    if dir_key in ("h", "horizontal"):
        dir_key = "h"
    elif dir_key in ("v", "vertical"):
        dir_key = "v"
    else:
        dir_key = "any"
    dropped = 0
    if filtered:
        kept: list[dict[str, Any]] = []
        for row in rows:
            pts = row.get("ptsMm")
            if not pts:
                dropped += 1
                continue
            if dir_key != "any" and row.get("dir") != dir_key:
                dropped += 1
                continue
            length = row.get("lengthMm")
            if min_length_mm is not None and (length is None or length < float(min_length_mm)):
                dropped += 1
                continue
            if max_length_mm is not None and (length is None or length > float(max_length_mm)):
                dropped += 1
                continue
            kept.append(row)
        rows = kept

    if near_mm is not None:
        target = [float(near_mm[0]), float(near_mm[1])]
        for row in rows:
            pts = row.get("ptsMm") or []
            if len(pts) >= 2:
                row["nearDistMm"] = round(_seg_dist2d(target, pts[0], pts[1]), 4)
            elif pts:
                row["nearDistMm"] = round(
                    math.hypot(float(pts[0][0]) - target[0],
                               float(pts[0][1]) - target[1]), 4)
        rows.sort(key=lambda r: r.get("nearDistMm", 1e9))
        if tol_mm:
            rows = [r for r in rows if r.get("nearDistMm", 1e9) <= float(tol_mm)]

    inside = sum(1 for r in rows
                 if r.get("ptsMm") and _inside_outline(r["ptsMm"][0], outline))
    elapsed = int((time.perf_counter() - t0) * 1000)
    _dwg_log("drawing_pick view=%s types=%s count=%s resolved=%d %dms"
             % (vname, counts, len(rows), resolved, elapsed))
    return {
        "ok": True,
        "view": vname,
        "viewType": vtype,
        "viewTypeName": VIEW_TYPE_NAMES.get(vtype, "view"),
        "outlineMm": outline,
        "types": counts,
        "count": len(rows),
        "entities": rows,
        "resolve": mode,
        "resolveUpgraded": upgraded,
        "resolved": resolved,
        "dropped": dropped,
        "insideOutline": "%d/%d" % (inside, len(rows)),
        "elapsedMs": elapsed,
    }


def _dwg_app(app=None):
    """拿 ISldWorks（用户开关只在 app 上）。已传入就直接用，否则连一次。"""
    if app is not None:
        return app
    try:
        return connect(launch=False)
    except Exception:  # noqa: BLE001
        return None


def _pref_toggle(app, code: int, value=None):
    """读/写用户开关；value=None 只读。拿不到返回 None，绝不抛。

    swInputDimValOnCreate（=10，反射 DLL 确认；12 是 swXTAssemSaveFormat，
    写错会悄悄改装配保存格式）关掉后建尺寸不再弹「输入值」模态框 ——
    这就是当年把工程图尺寸降级成只读的最大那根钉子。
    """
    if app is None:
        return None
    try:
        if value is None:
            return bool(_value(app, "GetUserPreferenceToggle", int(code)))
        return bool(_value(app, "SetUserPreferenceToggle", int(code), bool(value)))
    except Exception:  # noqa: BLE001
        return None


def _select_entity(ent, append: bool = False, view=None) -> bool:
    """选中实体：优先 IEntity.Select4，退回 IView.SelectEntity。

    `Select4(Append, SelectData)` 的 SelectData 同 Callout 一样要空 DISPATCH。
    """
    try:
        if bool(_value(ent, "Select4", bool(append), empty_dispatch())):
            return True
    except Exception:  # noqa: BLE001
        pass
    if view is not None:
        try:
            return bool(_value(view, "SelectEntity", ent, bool(append)))
        except Exception:  # noqa: BLE001
            return False
    return False


def _selection_count(doc) -> int | None:
    try:
        mgr = _value(doc, "SelectionManager")
        return int(_value(mgr, "GetSelectedObjectCount2", -1))
    except Exception:  # noqa: BLE001
        return None


def _selection_types(doc) -> list:
    """选择集里每个对象的 swSelectType_e（诊断"选中的到底是边还是尺寸"用）。"""
    out: list = []
    try:
        mgr = _value(doc, "SelectionManager")
        n = int(_value(mgr, "GetSelectedObjectCount2", -1))
        for i in range(1, n + 1):
            out.append(int(_value(mgr, "GetSelectedObjectType3", i, -1)))
    except Exception:  # noqa: BLE001
        pass
    return out


def _select_by_point(doc, pt_mm, kind: str = "EDGE", append: bool = False) -> bool:
    """按图纸坐标点选实体（`SelectByID2("", kind, x, y, 0, append, ...)`）。

    第三通道：同一对实体第二次建尺寸时，Select4 / IView.SelectEntity 会
    "返回 True 却把前一条顶掉"（计数 1→1），此时按坐标点选仍能把对象加进选择集。
    坐标就是 `_entity_geom` 给出的图纸 mm 端点/中点，单位换成米。
    """
    try:
        return bool(doc.Extension.SelectByID2(
            "", str(kind), float(pt_mm[0]) * 0.001, float(pt_mm[1]) * 0.001, 0.0,
            bool(append), 0, empty_dispatch(), 0))
    except Exception:  # noqa: BLE001
        return False


def _dwg_target(view, spec, resolve_limit: int = 400):
    """把调用方给的实体选择器解析成 (entity, geom)。

    spec 支持：
      {"index": 3, "type": "EDGE"}          按 GetVisibleEntities2 序号（确定性最高）
      {"pointMm": [x, y], "type": "EDGE"}   按图纸点就近（会自动解坐标）
      {"entityId": 1234}                    按边 GetID
      "EDGE#3"                              字符串简写
    """
    if spec in (None, "", {}):
        raise SwError("BAD_REQUEST：实体选择器为空")
    if isinstance(spec, str):
        raw = str(spec).strip()
        if "#" in raw:
            kind, _, idx = raw.partition("#")
            spec = {"type": kind.strip(), "index": int(idx.strip())}
        elif raw.isdigit():
            spec = {"index": int(raw)}
        else:
            raise SwError("BAD_REQUEST：实体选择器只认 EDGE#3 这种写法（收到 %r）" % raw)
    if not isinstance(spec, dict):
        raise SwError("BAD_REQUEST：实体选择器必须是对象或 EDGE#3 字符串")

    kind = str(spec.get("type") or "EDGE").strip().upper()
    if kind not in DWG_VISIBLE_TYPES:
        raise SwError("BAD_REQUEST：实体 type 只认 %s（收到 %r）"
                      % ("/".join(DWG_VISIBLE_TYPES), spec.get("type")))
    ents = _visible_entities(view, kind)
    if not ents:
        raise SwError("PICK_EMPTY：视图里没有可见的 %s（换个 type 或确认视图激活）" % kind)

    xform = _view_transform(view)
    scale = 1.0
    try:
        scale = float(_value(view, "ScaleDecimal"))
    except Exception:  # noqa: BLE001
        scale = 1.0

    index = spec.get("index")
    if index is not None:
        i = int(index)
        if i < 0 or i >= len(ents):
            raise SwError("PICK_RANGE：%s 只有 %d 条（index=%d 越界）"
                          % (kind, len(ents), i))
        return ents[i], _entity_geom(ents[i], xform, scale)

    entity_id = spec.get("entityId")
    if entity_id is not None:
        for ent in ents:
            if _entity_id(ent) == int(entity_id):
                return ent, _entity_geom(ent, xform, scale)
        raise SwError("PICK_MISS：没有 entityId=%s 的 %s" % (entity_id, kind))

    point = spec.get("pointMm") or spec.get("atMm")
    if point is None:
        raise SwError("BAD_REQUEST：实体选择器要有 index / pointMm / entityId 之一")
    best, best_geom, best_dist = None, None, None
    for ent in ents:
        geo = _entity_geom(ent, xform, scale)
        pts = geo.get("ptsMm")
        if not pts:
            continue
        if len(pts) >= 2:
            dist = _seg_dist2d(point, pts[0], pts[1])
        else:
            dist = math.hypot(float(pts[0][0]) - float(point[0]),
                              float(pts[0][1]) - float(point[1]))
        if best_dist is None or dist < best_dist:
            best, best_geom, best_dist = ent, geo, dist
    if best is None:
        raise SwError("PICK_EMPTY：%s 全部解析不出坐标（视图可能是空视图）" % kind)
    tol = float(spec.get("tolMm") or 3.0)
    if best_dist > tol:
        raise SwError("PICK_FAR：离 %s 最近的 %s 还有 %.2f mm（容差 %.2f）"
                      % (spec.get("pointMm"), kind, best_dist, tol))
    best_geom["nearDistMm"] = round(best_dist, 4)
    return best, best_geom


def _dwg_dim_collect(drw, include_sheet: bool = True,
                     with_position: bool = True) -> list[dict[str, Any]]:
    """收集全部显示尺寸（含图纸视图上的），按 FullName 去重。

    只用 `GetDisplayDimensions()` 数组：本机 `GetFirstDisplayDimension` 链
    对多数视图返回空（实测），`GetNext3/4/5` 干脆 MISSING。
    回包每个条目带 `dd`（COM 对象，仅供内部用，出口前要剥掉）。
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    views = drawing_views(drw, include_sheet=include_sheet)
    view_cache: dict[str, Any] = {}
    view = None
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        vname, vtype = _view_meta(view)
        if include_sheet or vtype != VIEW_TYPE_SHEET:
            view_cache[vname] = True
            dds = None
            try:
                dds = _value(view, "GetDisplayDimensions")
            except Exception:  # noqa: BLE001
                dds = None
            if dds is None:
                try:
                    cnt = int(_value(view, "GetDisplayDimensionCount"))
                    dds = view.IGetDisplayDimensions(cnt) if cnt > 0 else None
                except Exception:  # noqa: BLE001
                    dds = None
            items = list(dds) if isinstance(dds, (list, tuple)) else (
                [dds] if dds is not None else [])
            for dd in items:
                if dd is None:
                    continue
                try:
                    dim = _value(dd, "GetDimension2", 0)
                except Exception:  # noqa: BLE001
                    dim = None
                if dim is None:
                    continue
                try:
                    name = str(dim.FullName)
                except Exception:  # noqa: BLE001
                    name = ""
                if not name or name in seen:
                    continue
                seen.add(name)
                rec: dict[str, Any] = {
                    "name": name,
                    "view": vname,
                    "viewType": vtype,
                    "viewKind": "sheet" if vtype == VIEW_TYPE_SHEET else "model",
                    "valueMm": None,
                    "dimType": None,
                    "textMm": None,
                    "dd": dd,
                }
                try:
                    rec["valueMm"] = round(float(dim.SystemValue) * 1000.0, 4)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    rec["dimType"] = int(_value(dim, "GetType"))
                except Exception:  # noqa: BLE001
                    pass
                if with_position:
                    try:
                        ann = _value(dd, "GetAnnotation")
                        if ann is not None:
                            pos = _xyz_mm(_value(ann, "GetPosition"))
                            rec["textMm"] = [round(pos[0], 4), round(pos[1], 4)]
                    except Exception:  # noqa: BLE001
                        pass
                out.append(rec)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _delete_dim_by_name(drw, name: str) -> bool:
    """按精确名删一条显示尺寸（`SelectByID2(..,"DIMENSION")` + DeleteSelection2(0)）。

    比 D1..D5 名字爆破稳：爆破会连带删掉别人建的尺寸。
    """
    try:
        if not select_by_id2(drw, name, "DIMENSION"):
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        return bool(drw.Extension.DeleteSelection2(0))
    except Exception:  # noqa: BLE001
        return False


def drawing_dimensions(drw, action: str = "list", view_name: str = "",
                       name: str = "", names=None, position_mm=None,
                       include_sheet: bool = True,
                       with_position: bool = True) -> dict[str, Any]:
    """工程图尺寸清单管理：list / delete / move（`drawing_dimensions` 的底座）。

    args:
      action: list（默认）/ delete / move
      view_name: 只处理这个视图里的尺寸（空=全部；图纸视图默认也在内）
      name / names: delete/move 的目标尺寸名（FullName，如 "D1@图纸1"）
      position_mm: move 的新文字落点 [x, y]（图纸 mm）
      include_sheet: 默认 true，把图纸视图（草图尺寸）一起算进来

    list 回包 dims 里每条带 view/viewKind/valueMm/dimType/textMm；
    delete 回包带 deleted / missing；move 回包带 moved / beforeMm / afterMm。
    """
    act = str(action or "list").strip().lower()
    if act not in ("list", "delete", "move"):
        raise SwError("BAD_REQUEST：action 只认 list/delete/move（收到 %r）" % action)

    dims = _dwg_dim_collect(drw, include_sheet=include_sheet,
                            with_position=with_position)
    want_view = str(view_name or "").strip()
    if want_view:
        dims = [d for d in dims if want_view in d["view"] or d["view"] in want_view]

    def _clean(rec):
        return {k: v for k, v in rec.items() if k != "dd"}

    if act == "list":
        return {"ok": True, "action": "list", "count": len(dims),
                "views": drawing_views(drw, include_sheet=include_sheet),
                "dims": [_clean(d) for d in dims]}

    targets = [str(n) for n in (names or []) if str(n).strip()]
    if str(name or "").strip():
        targets.append(str(name).strip())
    if not targets:
        raise SwError("BAD_REQUEST：%s 必须给 name 或 names" % act)

    by_name = {d["name"]: d for d in dims}
    if act == "delete":
        deleted, missing = [], []
        for target in targets:
            if target not in by_name:
                missing.append(target)
                continue
            if _delete_dim_by_name(drw, target):
                deleted.append(target)
            else:
                missing.append(target)
        left = {d["name"] for d in _dwg_dim_collect(drw, include_sheet=include_sheet,
                                                   with_position=False)}
        still = [n for n in deleted if n in left]
        return {"ok": bool(deleted) and not still, "action": "delete",
                "deleted": deleted, "missing": missing, "stillPresent": still,
                "before": len(dims), "after": len(left)}

    # move：必须自己有 dd 才能 SetPosition；坐标万字一一对应（mm → 米）
    if position_mm is None:
        raise SwError("BAD_REQUEST：move 必须给 positionMm: [x, y]（图纸 mm）")
    pos = [float(position_mm[0]), float(position_mm[1])]
    moved, missing, before_after = [], [], {}
    for target in targets:
        rec = by_name.get(target)
        if rec is None or rec.get("dd") is None:
            missing.append(target)
            continue
        before = rec.get("textMm")
        ok = False
        try:
            ann = _value(rec["dd"], "GetAnnotation")
            ok = bool(_value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0))
        except Exception:  # noqa: BLE001
            ok = False
        after = None
        try:
            ann = _value(rec["dd"], "GetAnnotation")
            p = _xyz_mm(_value(ann, "GetPosition"))
            after = [round(p[0], 4), round(p[1], 4)]
        except Exception:  # noqa: BLE001
            after = None
        if ok:
            moved.append(target)
            before_after[target] = {"beforeMm": before, "afterMm": after}
        else:
            missing.append(target)
    return {"ok": bool(moved) and not missing, "action": "move",
            "moved": moved, "missing": missing, "positionMm": pos,
            "detail": before_after}


_DWG_TOL_TYPE_NAMES = {
    0: "none", 1: "basic", 2: "bilateral", 3: "limit", 4: "symmetric",
    5: "min", 6: "max", 7: "fit", 8: "fitWithTol", 9: "fitOnly",
    10: "block", 11: "general",
}
_DWG_FIT_TYPE_NAMES = {
    0: "user", 1: "clearance", 2: "transitional", 3: "press",
}


def _dwg_tol_read_number(tol, which: str):
    """读 IDimensionTolerance 的 Min/Max（米）。优先无 out 参数的 GetXxxValue，
    兼容 GetXxxValue2 的 (状态, 值) 元组返回。"""
    for meth in ("Get%sValue" % which, "Get%sValue2" % which):
        try:
            attr = getattr(tol, meth)
        except Exception:  # noqa: BLE001
            continue
        try:
            res = attr() if type(attr).__name__ in ("method", "builtin_function_or_method") else attr
        except Exception:  # noqa: BLE001
            continue
        if isinstance(res, (int, float)) and not isinstance(res, bool):
            return float(res)
        if isinstance(res, (tuple, list)):
            nums = [float(x) for x in res
                    if isinstance(x, (int, float)) and not isinstance(x, bool)]
            if len(nums) == 1:
                return nums[0]
            if len(nums) >= 2:
                # 状态位通常是 0/1；公差值在米单位下远小于 1
                if nums[0] in (0.0, 1.0) and nums[1] not in (0.0, 1.0):
                    return nums[1]
                if nums[1] in (0.0, 1.0) and nums[0] not in (0.0, 1.0):
                    return nums[0]
                return nums[1] if meth.endswith("2") else nums[0]
    return None


def _dwg_tol_read_fit(tol, dim):
    """读配合代号，返回 (hole, shaft)；读不到返回 (None, None)。"""
    hole = shaft = None
    try:
        val = _value(tol, "GetHoleFitValue")
        hole = str(val or "").strip() or None
    except Exception:  # noqa: BLE001
        try:
            hole = str(getattr(tol, "HoleFitValue", "") or "").strip() or None
        except Exception:  # noqa: BLE001
            hole = None
    try:
        val = _value(tol, "GetShaftFitValue")
        shaft = str(val or "").strip() or None
    except Exception:  # noqa: BLE001
        try:
            shaft = str(getattr(tol, "ShaftFitValue", "") or "").strip() or None
        except Exception:  # noqa: BLE001
            shaft = None
    if hole is None and shaft is None:
        try:
            combined = str(_value(dim, "GetToleranceFitValues") or "").strip()
        except Exception:  # noqa: BLE001
            combined = ""
        if combined:
            parts = re.split(r"\s*/\s*|\s+", combined, maxsplit=1)
            if len(parts) == 2:
                hole, shaft = parts[0].strip() or None, parts[1].strip() or None
    return hole, shaft


def _dwg_tol_state(dim) -> dict[str, Any]:
    """读取 IDimension.FullName 对应尺寸的公差状态（mm）。"""
    tol = _value(dim, "Tolerance")
    if tol is None:
        raise SwError("NO_TOLERANCE_OBJECT：这条尺寸没有 IDimensionTolerance 对象")
    type_code = int(_value(tol, "Type"))
    state: dict[str, Any] = {
        "type": type_code,
        "typeName": _DWG_TOL_TYPE_NAMES.get(type_code, str(type_code)),
        "minMm": None,
        "maxMm": None,
        "hole": None,
        "shaft": None,
        "fit": None,
        "fitType": None,
        "fitTypeName": None,
    }
    if type_code in (2, 3, 4, 7, 8, 9):
        min_m = _dwg_tol_read_number(tol, "Min")
        max_m = _dwg_tol_read_number(tol, "Max")
        if min_m is not None:
            state["minMm"] = round(min_m * 1000.0, 4)
        if max_m is not None:
            state["maxMm"] = round(max_m * 1000.0, 4)
    if type_code in (7, 8, 9):
        hole, shaft = _dwg_tol_read_fit(tol, dim)
        state["hole"] = hole
        state["shaft"] = shaft
        if hole and shaft:
            state["fit"] = "%s/%s" % (hole, shaft)
        try:
            fit_type = int(_value(tol, "FitType"))
            state["fitType"] = fit_type
            state["fitTypeName"] = _DWG_FIT_TYPE_NAMES.get(fit_type, str(fit_type))
        except Exception:  # noqa: BLE001
            pass
    if state["type"] in (2, 3, 4):
        state["upperMm"] = state["maxMm"]
        state["lowerMm"] = state["minMm"]
    return state


def _dwg_tol_redraw(drw) -> None:
    try:
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass


def _dwg_tol_set_values(tol, min_m: float, max_m: float) -> bool:
    """写上下偏差（米）。SetValues2 优先，失败再退 SetValues。"""
    try:
        ok = bool(_value(tol, "SetValues2", min_m, max_m, 1, ""))
    except Exception:  # noqa: BLE001
        ok = False
    if ok:
        return True
    try:
        return bool(_value(tol, "SetValues", min_m, max_m))
    except Exception:  # noqa: BLE001
        return False


def _dwg_tol_restore(drw, dim, state: dict[str, Any]) -> None:
    """尽力恢复到写入前状态，避免失败时图面留下半套标注。"""
    try:
        tol = _value(dim, "Tolerance")
        setattr(tol, "Type", int(state["type"]))
        if state["type"] in (2, 3, 4) and state.get("minMm") is not None and state.get("maxMm") is not None:
            _dwg_tol_set_values(tol, state["minMm"] / 1000.0, state["maxMm"] / 1000.0)
        elif state["type"] in (7, 8, 9) and (state.get("hole") or state.get("shaft")):
            try:
                _value(tol, "SetFitValues", state.get("hole") or "", state.get("shaft") or "")
            except Exception:  # noqa: BLE001
                pass
            if state.get("fitType") is not None:
                try:
                    setattr(tol, "FitType", int(state["fitType"]))
                except Exception:  # noqa: BLE001
                    pass
        _dwg_tol_redraw(drw)
    except Exception:  # noqa: BLE001
        pass


def _dwg_tol_close(a, b, eps: float = 0.0006) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= eps


def drawing_tolerance(drw, action: str = "set", name: str = "",
                      spec: dict[str, Any] | None = None,
                      nominal_mm=None) -> dict[str, Any]:
    """读写/清除工程图尺寸公差（IDimensionTolerance）。

    action:
      get   只读当前公差（类型、上下偏差、配合代号）
      set   按 spec 写入：symmetric / bilateral / limit / fit / basic / clear
      clear 清除公差（swTolNONE）

    写公差前先按 FullName 找到真实尺寸对象；写入后强制回读，不匹配就回滚并报
    TOL_READBACK_MISMATCH；SolidWorks 拒绝写入报 TOL_SET_FAILED。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_tolerance 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "set").strip().lower()
    if act not in ("get", "set", "clear"):
        raise SwError("BAD_REQUEST：action 只认 get / set / clear（收到 %r）" % action)
    target = str(name or "").strip()
    if not target:
        raise SwError("BAD_REQUEST：必须给 name（尺寸 FullName）")

    dims = _dwg_dim_collect(drw, include_sheet=True, with_position=False)
    rec = next((d for d in dims if d["name"] == target), None)
    if rec is None:
        raise SwError("DIM_NOT_FOUND：没找到尺寸 %r（先用 sw_dwg_dimensions action=list 看 FullName）"
                      % target)
    if rec.get("dd") is None:
        raise SwError("DIM_NOT_FOUND：尺寸 %r 没有可用的显示对象" % target)
    dim = _value(rec["dd"], "GetDimension2", 0)
    if dim is None:
        raise SwError("DIM_NOT_FOUND：尺寸 %r 取不到 IDimension" % target)

    before = _dwg_tol_state(dim)
    base = {"action": act, "name": target, "view": rec.get("view"),
            "dimValueMm": rec.get("valueMm")}

    if act == "get":
        return dict(base, ok=True, tolerance=before, before=before)

    if act == "clear":
        spec = {"kind": "clear", "tolType": 0}
    if not isinstance(spec, dict):
        raise SwError("BAD_REQUEST：set 缺少已归一化的公差规格")

    kind = str(spec.get("kind") or "").strip().lower()
    expected_type = int(spec.get("tolType", 0))
    tol = _value(dim, "Tolerance")
    if tol is None:
        raise SwError("NO_TOLERANCE_OBJECT：这条尺寸没有 IDimensionTolerance 对象")

    try:
        setattr(tol, "Type", expected_type)
        if kind in ("symmetric", "bilateral", "limit"):
            min_m = float(spec["minMm"]) / 1000.0
            max_m = float(spec["maxMm"]) / 1000.0
            ok = _dwg_tol_set_values(tol, min_m, max_m)
            if not ok:
                _dwg_tol_restore(drw, dim, before)
                raise SwError("TOL_SET_FAILED：SolidWorks 拒绝写入 %s 公差 %+g/%+g mm"
                              % (kind, spec["minMm"], spec["maxMm"]))
        elif kind in ("fit", "fit_only"):
            try:
                ok = bool(_value(tol, "SetFitValues",
                                 str(spec.get("hole") or ""), str(spec.get("shaft") or "")))
            except Exception as exc:  # noqa: BLE001
                _dwg_tol_restore(drw, dim, before)
                raise SwError("TOL_SET_FAILED：SetFitValues 调用失败（%s）" % exc)
            if not ok:
                _dwg_tol_restore(drw, dim, before)
                raise SwError("TOL_SET_FAILED：SolidWorks 拒绝写入配合代号 %s"
                              % spec.get("fitDisplay", ""))
        elif kind in ("basic", "clear"):
            pass
        else:
            raise SwError("BAD_REQUEST：未知公差 kind %r" % kind)
    except SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        _dwg_tol_restore(drw, dim, before)
        raise SwError("TOL_SET_FAILED：写公差异常（%s）" % exc)

    _dwg_tol_redraw(drw)
    after = _dwg_tol_state(dim)

    # ---------- 强制回读校验 ----------
    mismatch = None
    if after["type"] != expected_type:
        mismatch = "公差类型 期望 %s(%d)，回读 %s(%d)" % (
            _DWG_TOL_TYPE_NAMES.get(expected_type, "?"), expected_type,
            after["typeName"], after["type"])
    elif kind == "symmetric":
        val = float(spec["valueMm"])
        got_max = after.get("maxMm")
        got_min = after.get("minMm")
        ok_min = _dwg_tol_close(got_min, -val) or _dwg_tol_close(got_min, val)
        if not (_dwg_tol_close(got_max, val) and ok_min):
            mismatch = "对称公差 期望 ±%g mm，回读 min=%s / max=%s mm" % (val, got_min, got_max)
    elif kind in ("bilateral", "limit"):
        if not (_dwg_tol_close(after.get("minMm"), spec["minMm"])
                and _dwg_tol_close(after.get("maxMm"), spec["maxMm"])):
            mismatch = "公差 期望 下 %+g / 上 %+g mm，回读 下 %s / 上 %s mm" % (
                spec["minMm"], spec["maxMm"], after.get("minMm"), after.get("maxMm"))
    elif kind in ("fit", "fit_only"):
        want_h = str(spec.get("hole") or "").strip()
        want_s = str(spec.get("shaft") or "").strip()
        got_h = after.get("hole")
        got_s = after.get("shaft")
        if (got_h is None and got_s is None):
            # 个别 SW 版本/pywin32 组合读不回 GetHoleFitValue；写入已成功，明确标未核验
            after["readbackWarning"] = "回读不到孔/轴配合代号，需用 get 或界面复核"
        elif (got_h or "").casefold() != want_h.casefold() or (got_s or "").casefold() != want_s.casefold():
            mismatch = "配合代号 期望 %s/%s，回读 %s/%s" % (want_h, want_s, got_h, got_s)

    if mismatch:
        _dwg_tol_restore(drw, dim, before)
        raise SwError("TOL_READBACK_MISMATCH：%s（已尝试恢复原公差）" % mismatch)

    return dict(base, ok=True, tolerance=after, before=before, after=after,
                readbackVerified=not bool(after.get("readbackWarning")))


# ================= 工程图：表面粗糙度与基准标签（T26） =================
# 2026-12-25 SW2025 SP5.0 实机探测结论：
# - InsertSurfaceFinishSymbol3 传 LocX/LocY 常常落回原点；必须用
#   Annotation.SetPosition(x_m, y_m, 0) 摆位（米制），摆完仍保持挂接。
# - 先选中视图边再 InsertSurfaceFinishSymbol3(..., LeaderType=1, ...) 即挂到边上；
#   不选实体时落在当前视图（图纸1）上，IsAttached=False。
# - InsertDatumTag2 需要先选中视图边；默认标签 A，SetLabel 可改；
#   挂接的基准标签 SetPosition 只保证能推动标注位置，Y 可能受边约束。
# - DatumTag 没有 GetText；标签统一用 GetLabel/SetLabel 回读。
# - 删除标注：IAnnotation.Select2(False, 0) 选中后 IModelDoc2.EditDelete()。

_DWG_SF_SYM_TYPES = {
    "basic": 0,
    "machining": 1, "machining_required": 1, "machiningrequired": 1,
    "no_machining": 2, "nomachining": 2, "dont_machine": 2,
}
_DWG_SF_SYM_NAMES = {0: "basic", 1: "machining", 2: "no_machining"}
_DWG_DATUM_STYLES = {0: "default", 1: "square", 2: "round_gb"}
_DWG_ATTACH_OFFSET_MM = (12.0, 12.0)


def _dwg_ann_redraw(drw) -> None:
    try:
        _value(drw, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass


def _dwg_view_list(drw) -> list:
    out = []
    try:
        view = _value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while view is not None and guard < 64:
        guard += 1
        out.append(view)
        try:
            view = _value(view, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _dwg_ann_pos_mm(ann):
    try:
        pos = _xyz_mm(_value(ann, "GetPosition"))
        return [round(pos[0], 4), round(pos[1], 4)]
    except Exception:  # noqa: BLE001
        return None


def _dwg_ann_base(ann, view_name: str, vtype: int) -> dict[str, Any]:
    name = ""
    try:
        name = str(_value(ann, "GetName") or "")
    except Exception:  # noqa: BLE001
        pass
    attached_count = 0
    try:
        attached_count = int(_value(ann, "GetAttachedEntityCount2") or 0)
    except Exception:  # noqa: BLE001
        pass
    return {
        "name": name,
        "view": view_name,
        "viewType": vtype,
        "viewKind": "sheet" if vtype == VIEW_TYPE_SHEET else "model",
        "attached": attached_count > 0,
        "attachedCount": attached_count,
        "positionMm": _dwg_ann_pos_mm(ann),
    }


def _dwg_sf_state(sf, ann, view_name: str, vtype: int) -> dict[str, Any]:
    rec = _dwg_ann_base(ann, view_name, vtype)
    stype = None
    for meth in ("GetSymbolType", "GetSymbol"):
        try:
            val = _value(sf, meth)
            if val is not None:
                stype = int(val)
                break
        except Exception:  # noqa: BLE001
            continue
    texts: dict[str, str] = {}
    for idx, key in (
        (1, "materialAllowance"), (2, "productionMethod"),
        (3, "samplingLength"), (4, "otherRoughness"),
        (5, "maxRoughness"), (6, "minRoughness"),
        (7, "roughnessSpacing"),
    ):
        try:
            val = str(_value(sf, "GetText", idx) or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if val:
            texts[key] = val
    try:
        is_attached = bool(_value(sf, "IsAttached"))
        rec["isAttached"] = is_attached
        rec["attached"] = bool(rec["attached"] or is_attached)
    except Exception:  # noqa: BLE001
        pass
    rec.update({
        "symbolType": stype,
        "symbolTypeName": _DWG_SF_SYM_NAMES.get(stype, str(stype) if stype is not None else None),
        "text": texts.get("maxRoughness", ""),
        "texts": texts,
    })
    return rec


def _dwg_datum_state(tag, ann, view_name: str, vtype: int) -> dict[str, Any]:
    rec = _dwg_ann_base(ann, view_name, vtype)
    label = None
    try:
        label = str(_value(tag, "GetLabel") or "").strip()
    except Exception:  # noqa: BLE001
        label = None
    style = None
    try:
        style = int(_value(tag, "GetDisplayStyle"))
    except Exception:  # noqa: BLE001
        style = None
    rec.update({
        "label": label,
        "displayStyle": style,
        "displayStyleName": _DWG_DATUM_STYLES.get(style, str(style) if style is not None else None),
    })
    return rec


def _dwg_public(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if not str(k).startswith("_")}


def _dwg_collect_sf(drw) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for view in _dwg_view_list(drw):
        vname, vtype = _view_meta(view)
        items = None
        try:
            raw = _value(view, "GetSFSymbols")
            if raw is not None:
                items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        except Exception:  # noqa: BLE001
            items = None
        if items is None:
            items = []
            try:
                cnt = int(_value(view, "GetSFSymbolCount") or 0)
                if cnt > 0:
                    raw = _value(view, "IGetSFSymbols", cnt)
                    if raw is not None:
                        items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
            except Exception:  # noqa: BLE001
                items = []
        for sf in (items or []):
            if sf is None:
                continue
            try:
                ann = _value(sf, "GetAnnotation")
            except Exception:  # noqa: BLE001
                ann = None
            if ann is None:
                continue
            rec = _dwg_sf_state(sf, ann, vname, vtype)
            rec["_sf"] = sf
            rec["_ann"] = ann
            out.append(rec)
    return out


def _dwg_collect_datum(drw) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for view in _dwg_view_list(drw):
        vname, vtype = _view_meta(view)
        items: list = []
        try:
            raw = _value(view, "GetDatumTags")
            if raw is not None:
                items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        except Exception:  # noqa: BLE001
            items = []
        if not items:
            try:
                cnt = int(_value(view, "GetDatumTagCount") or 0)
                if cnt > 0:
                    tag = _value(view, "GetFirstDatumTag")
                    guard = 0
                    while tag is not None and guard < 64:
                        guard += 1
                        items.append(tag)
                        try:
                            tag = _value(tag, "GetNext")
                        except Exception:  # noqa: BLE001
                            break
            except Exception:  # noqa: BLE001
                pass
        for tag in items:
            if tag is None:
                continue
            try:
                ann = _value(tag, "GetAnnotation")
            except Exception:  # noqa: BLE001
                ann = None
            if ann is None:
                continue
            rec = _dwg_datum_state(tag, ann, vname, vtype)
            rec["_tag"] = tag
            rec["_ann"] = ann
            out.append(rec)
    return out


def _dwg_ann_delete(drw, ann) -> bool:
    """选中并删除一条标注（粗糙度符号/基准标签共用）。"""
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    ok = False
    try:
        ok = bool(_value(ann, "Select2", False, 0))
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        try:
            if int(_selection_count(drw) or 0) < 1:
                return False
        except Exception:  # noqa: BLE001
            return False
    try:
        _value(drw, "EditDelete")
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass
    return True


def _dwg_mid_mm(geo, view) -> list[float]:
    pts = list((geo or {}).get("ptsMm") or [])
    if pts:
        if len(pts) >= 2:
            return [(float(pts[0][0]) + float(pts[1][0])) / 2.0,
                    (float(pts[0][1]) + float(pts[1][1])) / 2.0]
        return [float(pts[0][0]), float(pts[0][1])]
    outline = _view_outline_mm(view) or [0, 0, 0, 0]
    return [(outline[0] + outline[2]) / 2.0, (outline[1] + outline[3]) / 2.0]


def _dwg_activate_and_select_edge(drw, view, target):
    """解析并选中视图里的实体；返回 (ent, geom)。与 drawing_dimension 同款激活/兜底。"""
    vname, _ = _view_meta(view)
    try:
        cur = _value(drw, "ActiveDrawingView")
        cur_name = str(_value(cur, "Name") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        cur_name = ""
    if cur_name != vname:
        try:
            _value(drw, "ActivateView", vname)
        except Exception:  # noqa: BLE001
            pass
    try:
        _value(drw, "ClearSelection2", True)
    except Exception:  # noqa: BLE001
        pass
    ent, geo = _dwg_target(view, target)
    ok = _select_entity(ent, False, view)
    cnt = _selection_count(drw)
    if (not ok) or (cnt is not None and cnt < 1):
        try:
            ok2 = bool(view.SelectEntity(ent, False))
        except Exception:  # noqa: BLE001
            ok2 = False
        cnt2 = _selection_count(drw)
        if (not ok2) or (cnt2 is not None and cnt2 < 1):
            raise SwError("PICK_FAILED：没选中视图实体（选择器 %r，选中数 %s）"
                          % (target, cnt2 if cnt2 is not None else cnt))
    return ent, geo


def _dwg_sf_text(ra=None, text: str = "") -> str:
    raw_text = str(text or "").strip()
    if raw_text:
        return raw_text
    if ra is None:
        raise SwError("BAD_REQUEST：必须给 ra（如 3.2，单位 μm）或 text（如 \"Ra 3.2\"）")
    if isinstance(ra, bool):
        raise SwError("BAD_REQUEST：ra 必须是数字或字符串（收到 bool）")
    if isinstance(ra, (int, float)):
        val = float(ra)
        if val <= 0:
            raise SwError("BAD_REQUEST：ra 必须 > 0（收到 %r）" % ra)
        return "Ra %g" % val
    s = str(ra).strip()
    if not s:
        raise SwError("BAD_REQUEST：ra 不能为空")
    if re.match(r"^ra\s*", s, re.IGNORECASE):
        rest = s[2:].strip()
        if not rest:
            raise SwError("BAD_REQUEST：ra 缺少数值（收到 %r）" % ra)
        return "Ra " + rest
    return "Ra " + s


def _dwg_sf_symbol_type(value) -> int:
    if value is None or str(value).strip() == "":
        return 1
    raw = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if raw.isdigit():
        code = int(raw)
        if code in _DWG_SF_SYM_NAMES:
            return code
    if raw in _DWG_SF_SYM_TYPES:
        return _DWG_SF_SYM_TYPES[raw]
    raise SwError("BAD_REQUEST：symbolType 只认 %s（收到 %r）"
                  % ("/".join(("basic", "machining", "no_machining")), value))


def _dwg_datum_label(value) -> str:
    raw = str(value if value is not None and str(value).strip() else "A").strip().upper()
    if not re.match(r"^[A-Z0-9]{1,4}$", raw):
        raise SwError("BAD_REQUEST：基准标签只认 1-4 位字母/数字（如 A/B/C），收到 %r" % value)
    return raw


def _dwg_ann_name_diff(all_recs, before_names: set[str]):
    return [r for r in all_recs if r.get("name") and r["name"] not in before_names]


def _dwg_ann_targets(name: str, names) -> list[str]:
    targets: list[str] = []
    if names:
        if isinstance(names, str):
            names = [names]
        for item in names:
            s = str(item or "").strip()
            if s:
                targets.append(s)
    if str(name or "").strip():
        targets.insert(0, str(name).strip())
    out: list[str] = []
    seen: set[str] = set()
    for item in targets:
        if item not in seen:
            seen.add(item)
            out.append(item)
    if not out:
        raise SwError("BAD_REQUEST：delete 必须给 name 或 names（先用 action=list 看标注名）")
    return out


def drawing_roughness(drw, action: str = "add", name: str = "", names=None,
                      ra=None, text: str = "", symbol_type="machining",
                      target=None, view_name: str = "",
                      position_mm=None, offset_mm=None) -> dict[str, Any]:
    """工程图表面粗糙度符号（ISFSymbol）：add / list / delete。

    add：
      - 给 target（与 sw_dwg_pick 同款的 {"type":"EDGE","index":N}）时先选中边，
        用 LeaderType=1 挂到边上并带引线，IsAttached=True；
      - 不给 target 时建独立符号，必须给 positionMm；
      - positionMm 是符号标注位置（图纸 mm），更新用 Annotation.SetPosition；
        挂接符号不给 positionMm 时默认放在所选边中点右上 12mm。
      - 写后强制回读文本、符号类型、挂接状态与位置，不一致回滚并报
        ANNOT_READBACK_MISMATCH。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_roughness 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "add").strip().lower()
    if act not in ("add", "list", "delete"):
        raise SwError("BAD_REQUEST：action 只认 add / list / delete（收到 %r）" % action)

    if act == "list":
        recs = _dwg_collect_sf(drw)
        want_view = str(view_name or "").strip()
        if want_view:
            recs = [r for r in recs if r.get("view") == want_view]
        items = [_dwg_public(r) for r in recs]
        return {"ok": True, "action": "list", "kind": "roughness",
                "items": items, "count": len(items)}

    if act == "delete":
        targets = _dwg_ann_targets(name, names)
        recs = _dwg_collect_sf(drw)
        before = len(recs)
        by_name = {r["name"]: r for r in recs if r.get("name")}
        deleted: list[str] = []
        missing: list[str] = []
        failed: list[str] = []
        for target_name in targets:
            rec = by_name.get(target_name)
            if rec is None:
                missing.append(target_name)
                continue
            if _dwg_ann_delete(drw, rec["_ann"]):
                deleted.append(target_name)
            else:
                failed.append(target_name)
        _dwg_ann_redraw(drw)
        after_recs = _dwg_collect_sf(drw)
        after_names = {r.get("name") for r in after_recs}
        still_present = [n for n in deleted if n in after_names]
        return {"ok": bool(deleted) and not missing and not failed and not still_present,
                "action": "delete", "kind": "roughness",
                "deleted": deleted, "missing": missing, "failed": failed,
                "stillPresent": still_present,
                "before": before, "after": len(after_recs)}

    # ---------------- add ----------------
    want_text = _dwg_sf_text(ra, text)
    sym_code = _dwg_sf_symbol_type(symbol_type)
    view = None
    ent = None
    geo = {}
    pos: list[float] | None = None
    if target is not None:
        view = _view_find(drw, str(view_name or ""))
        ent, geo = _dwg_activate_and_select_edge(drw, view, target)
        if position_mm is not None:
            pos = [float(position_mm[0]), float(position_mm[1])]
        else:
            mid = _dwg_mid_mm(geo, view)
            off = _DWG_ATTACH_OFFSET_MM
            if offset_mm is not None:
                off = (float(offset_mm[0]), float(offset_mm[1]))
            pos = [mid[0] + off[0], mid[1] + off[1]]
    else:
        if position_mm is None:
            raise SwError("BAD_REQUEST：不挂边（没给 target）时必须给 positionMm（符号落点）")
        pos = [float(position_mm[0]), float(position_mm[1])]

    before = _dwg_collect_sf(drw)
    before_names = {r.get("name") for r in before if r.get("name")}
    created_ann = None
    created_name = ""
    try:
        ext = _value(drw, "Extension")
        if ext is None:
            raise SwError("ANNOT_ADD_FAILED：取不到工程图 Extension，无法 InsertSurfaceFinishSymbol3")
        leader_type = 1 if target is not None else 0
        sf = _value(ext, "InsertSurfaceFinishSymbol3",
                    sym_code, leader_type, 0.0, 0.0, 0.0,
                    0, 0,
                    "", "", "", "",
                    want_text, "", "")
        if sf is None:
            raise SwError("ANNOT_ADD_FAILED：InsertSurfaceFinishSymbol3 返回空（符号没建成）")
        ann = _value(sf, "GetAnnotation")
        if ann is None:
            raise SwError("ANNOT_ADD_FAILED：新建粗糙度符号取不到 IAnnotation")
        created_ann = ann
        created_name = str(_value(ann, "GetName") or "")
        if not created_name or created_name in before_names:
            raise SwError("ANNOT_ADD_FAILED：没有拿到新标注名（%r 已存在或为空）" % created_name)

        ok_pos = bool(_value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0))
        if not ok_pos:
            raise SwError("ANNOT_POSITION_FAILED：SetPosition(%g, %g)mm 返回 False"
                          % (pos[0], pos[1]))
        _dwg_ann_redraw(drw)

        after = _dwg_collect_sf(drw)
        rec = next((r for r in after if r.get("name") == created_name), None)
        if rec is None:
            raise SwError("ANNOT_READBACK_MISMATCH：新建符号 %s 回读不到" % created_name)
        want_attached = target is not None
        mismatch = None
        if rec.get("text") != want_text:
            mismatch = "文本 期望 %r，回读 %r" % (want_text, rec.get("text"))
        elif rec.get("symbolType") != sym_code:
            mismatch = "符号类型 期望 %s(%s)，回读 %s(%s)" % (
                sym_code, _DWG_SF_SYM_NAMES.get(sym_code),
                rec.get("symbolType"), rec.get("symbolTypeName"))
        elif bool(rec.get("attached")) != want_attached:
            mismatch = "挂接状态 期望 %s，回读 %s（attachedCount=%s）" % (
                want_attached, rec.get("attached"), rec.get("attachedCount"))
        else:
            got_pos = rec.get("positionMm")
            if (not got_pos or abs(got_pos[0] - pos[0]) > 0.75
                    or abs(got_pos[1] - pos[1]) > 0.75):
                mismatch = "位置 期望 (%g, %g)mm，回读 %s" % (pos[0], pos[1], got_pos)
        if mismatch:
            raise SwError("ANNOT_READBACK_MISMATCH：%s（已回滚新建符号）" % mismatch)

        item = _dwg_public(rec)
        return {
            "ok": True, "action": "add", "kind": "roughness",
            "name": created_name, "view": rec.get("view"),
            "item": item, "readbackVerified": True,
            "requestedText": want_text, "requestedSymbolType": sym_code,
            "positionMm": pos, "before": len(before), "after": len(after),
        }
    except SwError:
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise
    except Exception as exc:  # noqa: BLE001
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise SwError("ANNOT_ADD_FAILED：新建粗糙度符号异常（%s: %s）"
                      % (type(exc).__name__, str(exc)[:160]))
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass


def drawing_datum(drw, action: str = "add", name: str = "", names=None,
                  label="A", target=None, view_name: str = "",
                  position_mm=None) -> dict[str, Any]:
    """工程图基准标签（IDatumTag）：add / list / delete。

    add 必须给 target（视图边实体选择器，与 sw_dwg_pick 同款）；先选中边再
    InsertDatumTag2()，随后 SetLabel 写 A/B/C 并回读。
    positionMm 可选：挂接标签的位置会受所选边约束，实际落点以回读为准。
    """
    if _doc_type(drw) != SW_DOC_DRAWING:
        raise SwError("BAD_REQUEST：drawing_datum 只对工程图有效（当前是 %s）"
                      % DOC_TYPE_NAMES.get(_doc_type(drw), "未知"))
    act = str(action or "add").strip().lower()
    if act not in ("add", "list", "delete"):
        raise SwError("BAD_REQUEST：action 只认 add / list / delete（收到 %r）" % action)

    if act == "list":
        recs = _dwg_collect_datum(drw)
        want_view = str(view_name or "").strip()
        if want_view:
            recs = [r for r in recs if r.get("view") == want_view]
        items = [_dwg_public(r) for r in recs]
        return {"ok": True, "action": "list", "kind": "datum",
                "items": items, "count": len(items)}

    if act == "delete":
        targets = _dwg_ann_targets(name, names)
        recs = _dwg_collect_datum(drw)
        before = len(recs)
        by_name = {r["name"]: r for r in recs if r.get("name")}
        deleted: list[str] = []
        missing: list[str] = []
        failed: list[str] = []
        for target_name in targets:
            rec = by_name.get(target_name)
            if rec is None:
                missing.append(target_name)
                continue
            if _dwg_ann_delete(drw, rec["_ann"]):
                deleted.append(target_name)
            else:
                failed.append(target_name)
        _dwg_ann_redraw(drw)
        after_recs = _dwg_collect_datum(drw)
        after_names = {r.get("name") for r in after_recs}
        still_present = [n for n in deleted if n in after_names]
        return {"ok": bool(deleted) and not missing and not failed and not still_present,
                "action": "delete", "kind": "datum",
                "deleted": deleted, "missing": missing, "failed": failed,
                "stillPresent": still_present,
                "before": before, "after": len(after_recs)}

    # ---------------- add ----------------
    if target is None:
        raise SwError("BAD_REQUEST：基准标签必须给 target（先用 sw_dwg_pick 选边）")
    want_label = _dwg_datum_label(label)
    view = _view_find(drw, str(view_name or ""))
    _dwg_activate_and_select_edge(drw, view, target)
    before = _dwg_collect_datum(drw)
    before_names = {r.get("name") for r in before if r.get("name")}
    created_ann = None
    created_name = ""
    try:
        tag = _value(drw, "InsertDatumTag2")
        if tag is None:
            raise SwError("ANNOT_ADD_FAILED：InsertDatumTag2 返回空（基准标签没建成）")
        ann = _value(tag, "GetAnnotation")
        if ann is None:
            raise SwError("ANNOT_ADD_FAILED：新建基准标签取不到 IAnnotation")
        created_ann = ann
        created_name = str(_value(ann, "GetName") or "")
        if not created_name or created_name in before_names:
            raise SwError("ANNOT_ADD_FAILED：没有拿到新标注名（%r 已存在或为空）" % created_name)
        if not bool(_value(tag, "SetLabel", want_label)):
            raise SwError("ANNOT_ADD_FAILED：SetLabel(%r) 返回 False" % want_label)
        if position_mm is not None:
            px, py = float(position_mm[0]), float(position_mm[1])
            if not bool(_value(ann, "SetPosition", px * 0.001, py * 0.001, 0.0)):
                raise SwError("ANNOT_POSITION_FAILED：SetPosition(%g, %g)mm 返回 False"
                              % (px, py))
        _dwg_ann_redraw(drw)

        after = _dwg_collect_datum(drw)
        rec = next((r for r in after if r.get("name") == created_name), None)
        if rec is None:
            raise SwError("ANNOT_READBACK_MISMATCH：新建基准标签 %s 回读不到" % created_name)
        mismatch = None
        if rec.get("label") != want_label:
            mismatch = "标签 期望 %r，回读 %r" % (want_label, rec.get("label"))
        elif not bool(rec.get("attached")):
            mismatch = "挂接状态 期望 True，回读 False（attachedCount=%s）" % rec.get("attachedCount")
        if mismatch:
            raise SwError("ANNOT_READBACK_MISMATCH：%s（已回滚新建基准标签）" % mismatch)

        item = _dwg_public(rec)
        return {
            "ok": True, "action": "add", "kind": "datum",
            "name": created_name, "view": rec.get("view"),
            "item": item, "readbackVerified": True,
            "requestedLabel": want_label,
            "positionMm": item.get("positionMm"),
            "before": len(before), "after": len(after),
        }
    except SwError:
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise
    except Exception as exc:  # noqa: BLE001
        if created_ann is not None:
            _dwg_ann_delete(drw, created_ann)
        raise SwError("ANNOT_ADD_FAILED：新建基准标签异常（%s: %s）"
                      % (type(exc).__name__, str(exc)[:160]))
    finally:
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass


def drawing_dimension(drw, a, b=None, kind: str = "auto", text_mm=None,
                      expect_mm=None, tol_mm: float = 0.05, view_name: str = "",
                      app=None, offset_mm=None) -> dict[str, Any]:
    """在工程图视图上建一条真驱动尺寸（`drawing_dimension` 的底座）。

    闸门（顺序照做，少一步就会踩对应的坑）：
      ① `swInputDimValOnCreate` 设 False（常量 10，反射 DLL 确认），
         finally 里恢复原值 —— 否则建尺寸弹「修改数值」模态框，调用直接挂死；
      ② 选中态用 `Select4` + `GetSelectedObjectCount2(-1)` 双校验，
         不拿 ActiveSketch 当判据（实测它建视图后恒非 None，完全不可信）；
      ③ 双实体必须**同源**（同为视图边线，或同为草图段），混用直接
         MIXED_ENTITY_SOURCE —— SW 会静默建不出来；
      ④ 建完按 `FullName` 与建前快照做差分，锁定**这一条**新尺寸再 SetPosition，
         绝不按名字前缀去猜，免得把别人的 D1 挪走；
      ⑤ 给了 expectMm 就回读 SystemValue×1000 自检，超差自动删掉刚建这条
         并返回 DIM_VALUE_MISMATCH（图面不留污染）。

    返回 {ok, name, valueMm, expectMm, deltaMm, view, kind, textMm,
          rolledBack, elapsedMs}
    """
    kind_key = str(kind or "auto").strip().lower()
    if kind_key not in DWG_DIM_MAKERS:
        raise SwError("BAD_REQUEST：kind 只认 %s（收到 %r）"
                      % ("/".join(DWG_DIM_MAKERS), kind))
    t0 = time.perf_counter()

    view = _view_find(drw, str(view_name or ""))
    vname, vtype = _view_meta(view)
    if vtype == VIEW_TYPE_SHEET and str(view_name or "").strip() == "":
        raise SwError("BAD_REQUEST：建尺寸要指定模型视图（不给 view 时拿到的是图纸本身）")
    # 激活目标视图再选实体：Add*Dimension2 把尺寸挂到"当前活动视图"上。
    # 但**重复激活**会把选择集弄成"追加失效"（2026-12-13 G29 实测：
    # 第二张尺寸的第二个实体 Select4 返回 True 却把前一条顶掉，1→1），
    # 所以先读 ActiveDrawingView，已经在目标视图上就不要再 ActivateView。
    try:
        cur = _value(drw, "ActiveDrawingView")
        cur_name = str(_value(cur, "Name") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        cur_name = ""
    if cur_name != vname:
        try:
            _value(drw, "ActivateView", vname)
        except Exception:  # noqa: BLE001
            pass

    before = {d["name"] for d in _dwg_dim_collect(drw, with_position=False)}
    ent_a, geo_a = _dwg_target(view, a)
    ent_b, geo_b = (_dwg_target(view, b) if b is not None else (None, None))
    if kind_key in ("diameter", "radius"):
        if ent_b is not None:
            raise SwError("BAD_REQUEST：%s 只吃单条实体（b 要留空）" % kind_key)
    elif ent_b is None:
        raise SwError("BAD_REQUEST：%s 需要两条同源实体（a 和 b）" % kind_key)

    if ent_b is not None:
        ta = geo_a.get("entityType")
        tb = geo_b.get("entityType")
        if ta != tb:
            raise SwError("MIXED_ENTITY_SOURCE：a=%s / b=%s 不同源，"
                          "混用视图边线与草图段 SW 会静默建不出来" % (ta, tb))

    # 文字落点：显式 textMm 优先，否则取所选几何中点并叠 offset
    if text_mm is not None:
        pos = [float(text_mm[0]), float(text_mm[1])]
    else:
        pts = list(geo_a.get("ptsMm") or [])
        pts += list((geo_b or {}).get("ptsMm") or [])
        if not pts:
            outline = _view_outline_mm(view) or [0, 0, 0, 0]
            pos = [(outline[0] + outline[2]) / 2.0, (outline[1] + outline[3]) / 2.0]
        else:
            pos = [sum(float(p[0]) for p in pts) / len(pts),
                   sum(float(p[1]) for p in pts) / len(pts)]
    if offset_mm is not None:
        pos = [pos[0] + float(offset_mm[0]), pos[1] + float(offset_mm[1])]

    app_obj = _dwg_app(app)
    old_pref = _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, None)
    created_name = ""
    value_mm = None
    rolled_back = False
    sel_attempts: list[dict[str, Any]] = []
    sel_order = ""
    try:
        _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, False)
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass

        expect_sel = 2 if ent_b is not None else 1

        def _try_select(order, tag: str):
            """按给定顺序逐条选中；Select4 → SelectEntity → 坐标点选 三通道兜底。"""
            try:
                _value(drw, "ClearSelection2", True)
            except Exception:  # noqa: BLE001
                pass
            picked = 0
            trace: list[str] = []
            for slot, item in enumerate(order):
                ent, pt = item if isinstance(item, tuple) else (item, None)
                append = slot > 0
                cnt0 = _selection_count(drw)
                ok = _select_entity(ent, append, view)
                cnt1 = _selection_count(drw)
                trace.append("%s#%d Select4=%s %s->%s" % (tag, slot, ok, cnt0, cnt1))
                if ok and cnt1 is not None and cnt1 >= picked + 1:
                    picked += 1
                    continue
                # Select4 吃进去却不进选择集（追加被吞）→ 退回 IView.SelectEntity
                try:
                    ok2 = bool(view.SelectEntity(ent, True))
                except Exception:  # noqa: BLE001
                    ok2 = False
                cnt2 = _selection_count(drw)
                trace.append("%s#%d SelectEntity=%s ->%s" % (tag, slot, ok2, cnt2))
                if ok2 and cnt2 is not None and cnt2 >= picked + 1:
                    picked += 1
                    continue
                # 两条通道都"假成功" → 按实体中点坐标点选（同样的追加语义）
                if pt:
                    ok3 = _select_by_point(drw, pt, tag_kind, True)
                    cnt3 = _selection_count(drw)
                    trace.append("%s#%d SelectByID2=%.2f,%.2f %s->%s"
                                 % (tag, slot, float(pt[0]), float(pt[1]), ok3, cnt3))
                    if ok3 and cnt3 is not None and cnt3 >= picked + 1:
                        picked += 1
                        continue
                return picked, trace
            return picked, trace

        def _mid_pt(geo):
            pts = (geo or {}).get("ptsMm") or []
            if not pts:
                return None
            if len(pts) >= 2:
                return [(float(pts[0][0]) + float(pts[1][0])) / 2.0,
                        (float(pts[0][1]) + float(pts[1][1])) / 2.0]
            return [float(pts[0][0]), float(pts[0][1])]

        pairs = [(ent_a, _mid_pt(geo_a))]
        if ent_b is not None:
            pairs.append((ent_b, _mid_pt(geo_b)))
        tag_kind = "EDGE"
        try:
            tag_kind = str(_value(ent_a, "GetType"))
            tag_kind = {1: "EDGE", 2: "FACE", 3: "VERTEX", 10: "SKETCHSEGMENT"}.get(
                int(tag_kind), "EDGE")
        except Exception:  # noqa: BLE001
            tag_kind = "EDGE"
        # 门控以"尺寸真的建出来"为准，而不是只看选择集计数：
        # 2026-12-13 G29 实测，同一对边在同一视图上第二次建尺寸时，
        # Select4/SelectEntity 都返回 True 且实际把前一条顶掉（计数 1→1），
        # 但当时 Add*Dimension2 依然能用这对实体建出正确尺寸 ——
        # 说明计数不可靠、建尺寸本身才是可标注态的真凭据。
        maker = DWG_DIM_MAKERS[kind_key]
        orders = [("F", pairs)]
        if len(pairs) > 1:
            orders.append(("R", list(reversed(pairs))))
        dd = None
        for tag, order in orders:
            picked, trace = _try_select(order, tag)
            sel_types = _selection_types(drw)
            sel_attempts.append({"order": tag, "picked": picked,
                                 "expect": expect_sel, "selectedTypes": sel_types,
                                 "trace": " / ".join(trace)})
            dd = _value(drw, maker, pos[0] * 0.001, pos[1] * 0.001, 0.0)
            if dd is not None:
                sel_order = tag
                break
        if dd is None:
            raise SwError("ADD_DIM_FAILED：%s 返回 None（选不中/实体不同源/"
                          "该约束已存在）；选择尝试 %s" % (maker, sel_attempts))
        dim = _value(dd, "GetDimension2", 0)
        if dim is None:
            raise SwError("ADD_DIM_FAILED：%s 建的尺寸取不到 IDimension" % maker)
        created_name = str(dim.FullName)
        if created_name in before:
            raise SwError("DIM_REEXISTING：新建的 %r 本来就在图面上（没有新建成功）"
                          % created_name)
        value_mm = round(float(dim.SystemValue) * 1000.0, 4)

        try:
            ann = _value(dd, "GetAnnotation")
            _value(ann, "SetPosition", pos[0] * 0.001, pos[1] * 0.001, 0.0)
        except Exception:  # noqa: BLE001
            pass

        if expect_mm is not None:
            delta = abs(value_mm - float(expect_mm))
            if delta > float(tol_mm):
                if _delete_dim_by_name(drw, created_name):
                    rolled_back = True
                raise SwError("DIM_VALUE_MISMATCH：%s 实测 %.4f mm，期望 %.4f，"
                              "差 %.4f > %.4f；已删除刚建这条（rolledBack=%s）"
                              % (created_name, value_mm, float(expect_mm),
                                 delta, float(tol_mm), rolled_back))
    finally:
        if old_pref is not None:
            _pref_toggle(app_obj, PREF_INPUT_DIM_ON_CREATE, old_pref)
        try:
            _value(drw, "ClearSelection2", True)
        except Exception:  # noqa: BLE001
            pass

    text_after = None
    try:
        dims = _dwg_dim_collect(drw, with_position=True)
        rec = next((d for d in dims if d["name"] == created_name), None)
        if rec:
            text_after = rec.get("textMm")
    except Exception:  # noqa: BLE001
        text_after = None

    elapsed = int((time.perf_counter() - t0) * 1000)
    _dwg_log("drawing_dimension %s %s -> %s = %.4f mm (%dms)"
             % (kind_key, vname, created_name, value_mm or 0.0, elapsed))
    return {
        "ok": True,
        "name": created_name,
        "valueMm": value_mm,
        "expectMm": None if expect_mm is None else float(expect_mm),
        "deltaMm": None if expect_mm is None else round(abs(value_mm - float(expect_mm)), 4),
        "view": vname,
        "viewType": vtype,
        "kind": kind_key,
        "maker": DWG_DIM_MAKERS[kind_key],
        "requestedTextMm": [round(pos[0], 4), round(pos[1], 4)],
        "textMm": text_after,
        "expectationApplied": expect_mm is not None,
        "rolledBack": rolled_back,
        "inputDimPopupSuppressed": True,
        "selectionOrder": sel_order,
        "selection": sel_attempts,
        "elapsedMs": elapsed,
    }


# ---------------------------------------------------------------------------
# 剖面视图（图形剖切）—— 2026-12-15 补
# ---------------------------------------------------------------------------
# 对应 SW 的「视图 > 显示 > 剖面视图」面板（工程图之外的零件/装配都用这套）：
#   剖面方法：平面副 / 分区        -> ZonalSection
#   剖面选项：显示剖面盖           -> ShowSectionCap
#             保留顶盖颜色         -> KeepCapColor
#             仅限图形的剖面       -> GraphicsOnlySection
#   剖面 1：基准面/面 + 偏移 + 旋转 X/Y + 反向 + 颜色
#             -> FirstPlane / FirstOffset / FirstRotationX / FirstRotationY
#                / FirstReverseDirection / FirstColor
#
# 三条实测出来的硬约束（2026-12-15，SW2024 SP0.1）：
#   ① `doc.ModelViewManager` 返回的对象**没有类型信息**，按名字查成员一律
#      「找不到成员」；只有按 dispid 调才通（InvokeTypes）。故本段全部走 dispid。
#   ② `ISectionViewData.GetFirstPlaneParameters()` **会把 SW 弄崩**
#      （RPC 失败、进程直接没了）。别调；要读数就截图看。
#   ③ 剖面是**显示状态**，不是特征：`inspect` 的体积/面数/包围盒一点不变，
#      SaveBMP 截出来的图**是带剖切的**（实测：flip=false 时整件被切光成空白，
#      rx=45° 时底口明显斜切），所以判"切没切对"只能看图，不能看数字。
#
# 方向语义（实测，base=上视基准面，件占 y∈[0,60]）：
#   FirstReverseDirection=False → 切掉基准面**法向所指**那一侧（整件消失=全切光）
#   FirstReverseDirection=True  → 切掉另一侧（整件保留）
#   偏移单位**米**、旋转单位**弧度**（写 0.5236 就是 30°）。

_SECTION_DISPID = {
    # 三个剖切面各自的六件套
    "FirstPlane": 1, "SecondPlane": 2, "ThirdPlane": 3,
    "FirstOffset": 4, "SecondOffset": 5, "ThirdOffset": 6,
    "FirstRotationX": 7, "SecondRotationX": 8, "ThirdRotationX": 9,
    "FirstRotationY": 10, "SecondRotationY": 11, "ThirdRotationY": 12,
    "FirstColor": 13, "SecondColor": 14, "ThirdColor": 15,
    "FirstReverseDirection": 16, "SecondReverseDirection": 17,
    "ThirdReverseDirection": 18,
    # 面板开关
    "ShowSectionCap": 19, "Redraw": 23, "KeepCapColor": 24,
    "GraphicsOnlySection": 25, "ZonalSection": 27, "SectionedZones": 28,
    "SelectiveSection": 29, "ExcludeSelectedItems": 30,
    "TransparentSection": 32, "SectionTransparentItemsTransparent": 33,
    "TransparencyValue": 34,
}

# 属性类型：9=IDispatch / 5=R8 / 3=Long / 11=Bool
_SECTION_VT = {
    "FirstPlane": 9, "SecondPlane": 9, "ThirdPlane": 9,
    "FirstOffset": 5, "SecondOffset": 5, "ThirdOffset": 5,
    "FirstRotationX": 5, "SecondRotationX": 5, "ThirdRotationX": 5,
    "FirstRotationY": 5, "SecondRotationY": 5, "ThirdRotationY": 5,
    "FirstColor": 3, "SecondColor": 3, "ThirdColor": 3,
    "FirstReverseDirection": 11, "SecondReverseDirection": 11,
    "ThirdReverseDirection": 11,
    "ShowSectionCap": 11, "Redraw": 11, "KeepCapColor": 11,
    "GraphicsOnlySection": 11, "ZonalSection": 11, "SectionedZones": 3,
    "SelectiveSection": 11, "ExcludeSelectedItems": 11,
    "TransparentSection": 11, "SectionTransparentItemsTransparent": 11,
    "TransparencyValue": 5,
}

_SECTION_FACES = ("First", "Second", "Third")


def _sec_log(msg):
    """本段自带的日志：sw_com 里那个全局 log() 其实没定义（694 行是潜在 NameError），
    所以这里不借它，直接写 stderr —— 桥的 stderr 尾巴会收进去。"""
    try:
        sys.stderr.write("sw_forge section: %s\n" % msg)
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def _mvm(doc):
    """拿 IModelViewManager（按 dispid 用，别按名字）。"""
    try:
        mv = doc.ModelViewManager
    except Exception as exc:  # noqa: BLE001
        raise SwError("COM_NULL：拿不到 ModelViewManager（%s）" % exc)
    if mv is None:
        raise SwError("COM_NULL：ModelViewManager 是空")
    return mv


def _sec_new_data(mv):
    """CreateSectionViewData()：dispid 23。返回裸 IDispatch。"""
    try:
        raw = _sec_ole(mv).InvokeTypes(23, 0, 1, (9, 0), ())
    except Exception as exc:  # noqa: BLE001
        raise SwError("SECTION_DATA_FAILED：CreateSectionViewData 失败（%s）" % exc)
    if raw is None:
        raise SwError("SECTION_DATA_FAILED：CreateSectionViewData 回了空")
    return raw


def _sec_ole(obj):
    """裸 PyIDispatch 本身就是 ole 对象（没有 ._oleobj_）；CDispatch 才要拆一层。"""
    return getattr(obj, "_oleobj_", obj)


def _sec_set(data, name, value):
    disp = _SECTION_DISPID[name]
    vt = _SECTION_VT[name]
    if vt == 11:
        value = bool(value)
    elif vt == 5:
        value = float(value)
    elif vt == 3:
        value = int(value)
    # argTypes 必须和实参个数对齐（pythoncom 会校验 size <= nargs，多了少了都报 TypeError）
    _sec_ole(data).InvokeTypes(disp, 0, 4, (0, 0), ((vt, 1),), value)


def _sec_get(data, name):
    disp = _SECTION_DISPID[name]
    vt = _SECTION_VT[name]
    return _sec_ole(data).InvokeTypes(disp, 0, 2, (vt, 0), ())


def _sec_color(value):
    """颜色：'#RRGGBB' / 'RRGGBB' / [r,g,b] / 0xBBGGRR 整数 → SW 的 COLORREF。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        if len(value) < 3:
            raise SwError("BAD_REQUEST：颜色数组要 3 个数 [r,g,b]")
        r, g, b = [max(0, min(255, int(v))) for v in value[:3]]
        return (b << 16) | (g << 8) | r
    if isinstance(value, int):
        return value
    s = str(value).strip().lstrip("#")
    if len(s) != 6:
        raise SwError("BAD_REQUEST：颜色要 '#RRGGBB' 六位十六进制，收到 %r" % value)
    r = int(s[0:2], 16)
    g = int(s[2:4], 16)
    b = int(s[4:6], 16)
    return (b << 16) | (g << 8) | r


def _face_is_planar(face):
    """面是不是平面：True / False / None(读不出来)。

    实测（SW2024 + 本机 pythoncom）：选中集里拿到的 face 是**没有类型信息的
    CDispatch**，`face.GetSurface()` 按方法调会「找不到成员」，但 `face.GetSurface`
    当**属性**读就正常；拿到的 ISurface 上 `IsPlane` / `Identity` 同样是属性
    （`surf.IsPlane()` 会报 'bool' object is not callable）。
    Identity：4001=平面 4002=圆柱 —— 平面这条路读不出来时用它兜底。
    """
    surf = None
    for getter in (lambda: _value(face, "GetSurface"),
                   lambda: _value(face, "GetSurface")):
        try:
            surf = getter()
            if surf is not None:
                break
        except Exception:  # noqa: BLE001
            continue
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


def _face_plane(face):
    """平面面 → (normal, point_m, area_mm2)；不是平面返回 None。

    ISurface 上这些全是**属性**（PlaneParams / Identity / IsPlane），
    平面面的 PlaneParams 前 3 个数是法向、后 3 个是面上一点（实测：
    顶面 = (0,1,0, 0,0.06,0)）。非平面面这几个数是垃圾，所以先看 Identity
    （4001=平面）。
    """
    try:
        surf = _value(face, "GetSurface")
        ident = _value(surf, "Identity")
    except Exception:  # noqa: BLE001
        return None
    try:
        if int(ident) != 4001:
            return None
    except Exception:  # noqa: BLE001
        return None
    try:
        pp = [float(v) for v in _value(surf, "PlaneParams")]
    except Exception:  # noqa: BLE001
        return None
    if len(pp) < 6:
        return None
    area = None
    try:
        area = round(float(_value(face, "GetArea")) * 1e6, 3)
    except Exception:  # noqa: BLE001
        area = None
    return pp[0:3], pp[3:6], area


def _face_box_m(face):
    """面的包围盒（米）：(xmin,ymin,zmin,xmax,ymax,zmax)，读不到返回 None。"""
    try:
        box = [float(v) for v in _value(face, "GetBox")]
    except Exception:  # noqa: BLE001
        return None
    return box if len(box) >= 6 else None


def _planar_face_at(doc, point_mm, tol_mm: float = 0.05):
    """找"这个点落在哪张平面面上"——**不看当前视角**，只按几何判。

    为什么不用 `SelectByID2("", "FACE", x,y,z)`：那玩意是按**屏幕投影**选面的，
    同样的模型点，换一个视角就选到别的面（实测：点上在顶面，前视下选回来的是
    圆柱侧面，Identity=4002）。判"任意面"必须离线算：
      面是平面 && |n·(P-P0)| <= 容差 && 点落在面包围盒里（放容差）
    多张面都中时取离得最近的那张。
    返回 (face, {"normal","point_mm","area_mm2"}) 或 None。
    """
    pt = [float(v) * MM for v in point_mm[:3]]
    tol = max(float(tol_mm), 0.001) * MM
    best = None
    try:
        bodies = doc.GetBodies2(0, True) or []
    except Exception:  # noqa: BLE001
        bodies = []
    for body in bodies:
        try:
            faces = body.GetFaces() or []
        except Exception:  # noqa: BLE001
            continue
        for face in faces:
            plane = _face_plane(face)
            if plane is None:
                continue
            n, p0, area = plane
            d = abs(sum((pt[i] - p0[i]) * n[i] for i in range(3)))
            if d > tol:
                continue
            box = _face_box_m(face)
            if box is not None:
                inside = (box[0] - tol <= pt[0] <= box[3] + tol
                          and box[1] - tol <= pt[1] <= box[4] + tol
                          and box[2] - tol <= pt[2] <= box[5] + tol)
                if not inside:
                    continue
            if best is None or d < best[0]:
                best = (d, face, {
                    "kind": "face",
                    "face_point_mm": [round(float(v), 4) for v in point_mm[:3]],
                    "normal": [round(v, 5) for v in n],
                    "plane_point_mm": [round(v / MM, 4) for v in p0],
                    "area_mm2": area,
                    "planar": True,
                    "offsetMm": round(d / MM, 4),
                })
    if best is None:
        return None
    return best[1], best[2]


def _section_plane_object(doc, args):
    """解析第一剖切面的对象：基准面名 / 实体平面。

    返回 (obj, desc)。`face_point_mm` 优先（"任意面"就靠它）。
    """
    pt = args.get("face_point_mm") or args.get("face_at") or args.get("at_mm")
    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
        hit = _planar_face_at(doc, pt)
        if hit is None:
            raise SwError(
                "NOT_PLANAR：(%s) 这个点没落在任何平面面上。"
                "要么点在曲面上（圆柱/孔壁/球面），要么根本不在实体上。"
                "换一个平面上的点，或用 on=前视/上视/右视/基准面N。"
                % ", ".join("%.2f" % float(v) for v in pt[:3]))
        return hit[0], hit[1]

    on = str(args.get("on") or args.get("plane") or "front").strip()
    name, feat = _pick_plane(doc, on)
    _clear_selection(doc)
    if not select_plane(doc, name, feat):
        raise SwError("SELECT_FAILED：选不中基准面 %r" % name)
    try:
        obj = doc.SelectionManager.GetSelectedObject6(1, -1)
    except Exception:  # noqa: BLE001
        obj = None
    if obj is None:
        raise SwError("SELECT_FAILED：选中了 %r 但取不到对象" % name)
    return obj, {"kind": "plane", "name": name}


def _section_fill(data, prefix, spec):
    """给第 N 个剖切面填参数（prefix = First / Second / Third）。"""
    if spec.get("plane_obj") is not None:
        _sec_set(data, "%sPlane" % prefix, spec["plane_obj"])
    if spec.get("offset_m") is not None:
        _sec_set(data, "%sOffset" % prefix, float(spec["offset_m"]))
    if spec.get("rot_x_rad") is not None:
        _sec_set(data, "%sRotationX" % prefix, float(spec["rot_x_rad"]))
    if spec.get("rot_y_rad") is not None:
        _sec_set(data, "%sRotationY" % prefix, float(spec["rot_y_rad"]))
    if spec.get("reverse") is not None:
        _sec_set(data, "%sReverseDirection" % prefix, bool(spec["reverse"]))
    if spec.get("color") is not None:
        _sec_set(data, "%sColor" % prefix, int(spec["color"]))


def section_view(doc, args=None) -> dict[str, Any]:
    """剖面视图：任意基准面/任意平面 + 偏移 + 双轴旋转，看内部。

    参数（全部可选）：
      on            基准面：front/top/right 或 `基准面1` 这类名字（默认 front）
      face_point_mm 直接在实体平面上剖：[x,y,z]（mm），优先于 on —— "任意面"
      offset_mm     沿法向偏移（mm，默认 0）
      rot_x_deg     绕面内 X 轴转（度，默认 0）
      rot_y_deg     绕面内 Y 轴转（度，默认 0）
      reverse       反向：默认切掉法向所指那一侧
      cap           显示剖面盖（默认 true）
      cap_color     盖色 '#RRGGBB' / [r,g,b]
      keep_cap_color 保留顶盖颜色
      graphics_only 仅限图形的剖面
      zonal         分区剖
      transparent   剖切剩余部分半透明
      transparency  透明度 0~1（配合 transparent）
      clear         先把已有剖面视图删掉（默认 true，等同"改一个而不是叠一个"）
      remove        只删不建
      second/third  第二/第三个剖切面，字段同上（plane_obj 内部用）

    返回：实际生效的参数回读 + 一句"这是显示状态、别拿体积当证据"的提示。
    """
    args = args or {}
    _require_part_or_assembly(doc)
    mv = _mvm(doc)

    removed = False
    if args.get("remove"):
        removed = _sec_call_remove(mv)
        _redraw(doc)
        return {"ok": True, "removed": removed, "created": False,
                "note": "已删除剖面视图" if removed else "本来就没有剖面视图（removed=false 不是失败）"}

    if bool(args.get("clear", True)):
        try:
            removed = _sec_call_remove(mv)
        except Exception as exc:  # noqa: BLE001
            _sec_log("删旧剖面失败（可能本来就没有）: %s" % exc)
            removed = False

    plane_obj, plane_desc = _section_plane_object(doc, args)

    data = _sec_new_data(mv)

    spec_main = {
        "plane_obj": plane_obj,
        "offset_m": float(args.get("offset_mm") or 0.0) * MM,
        "rot_x_rad": math.radians(float(args.get("rot_x_deg") or 0.0)),
        "rot_y_rad": math.radians(float(args.get("rot_y_deg") or 0.0)),
        "reverse": bool(args.get("reverse", False)),
        "color": _sec_color(args.get("cap_color")),
    }
    _section_fill(data, "First", spec_main)

    # 面板开关
    _sec_set(data, "ShowSectionCap", bool(args.get("cap", True)))
    if args.get("keep_cap_color") is not None:
        _sec_set(data, "KeepCapColor", bool(args.get("keep_cap_color")))
    if args.get("graphics_only") is not None:
        _sec_set(data, "GraphicsOnlySection", bool(args.get("graphics_only")))
    if args.get("zonal") is not None:
        _sec_set(data, "ZonalSection", bool(args.get("zonal")))
    if args.get("transparent") is not None:
        _sec_set(data, "TransparentSection", bool(args.get("transparent")))
        if args.get("transparency") is not None:
            _sec_set(data, "TransparencyValue",
                     max(0.0, min(1.0, float(args.get("transparency")))))

    extra = []
    for prefix, argname in (("Second", "second"), ("Third", "third")):
        spec = args.get(argname)
        if not isinstance(spec, dict):
            continue
        sub_args = dict(spec)
        if sub_args.get("face_point_mm") or sub_args.get("on") or sub_args.get("plane"):
            obj2, desc2 = _section_plane_object(doc, sub_args)
            extra.append({argname: desc2})
        else:
            obj2 = None
        _section_fill(data, prefix, {
            "plane_obj": obj2,
            "offset_m": None if sub_args.get("offset_mm") is None
            else float(sub_args["offset_mm"]) * MM,
            "rot_x_rad": None if sub_args.get("rot_x_deg") is None
            else math.radians(float(sub_args["rot_x_deg"])),
            "rot_y_rad": None if sub_args.get("rot_y_deg") is None
            else math.radians(float(sub_args["rot_y_deg"])),
            "reverse": sub_args.get("reverse"),
            "color": _sec_color(sub_args.get("cap_color")) if sub_args.get("cap_color") else None,
        })

    _sec_set(data, "Redraw", True)
    created = _sec_call_create(mv, data)
    _redraw(doc)
    dirty_before = None
    try:
        dirty_before = is_dirty(doc)
    except Exception:  # noqa: BLE001
        pass

    if not created:
        raise SwError("SECTION_FAILED：CreateSectionView 回了 False"
                      "（基准面/面是否真的选中了？这个件有没有实体？）")

    return {
        "ok": True,
        "created": True,
        "removed": removed,
        "plane": plane_desc,
        "offsetMm": round(float(args.get("offset_mm") or 0.0), 4),
        "rotXDeg": round(float(args.get("rot_x_deg") or 0.0), 4),
        "rotYDeg": round(float(args.get("rot_y_deg") or 0.0), 4),
        "reverse": bool(args.get("reverse", False)),
        "cap": bool(args.get("cap", True)),
        "capColor": args.get("cap_color"),
        "extraFaces": extra,
        "dirty": dirty_before,
        "note": ("剖面是显示状态不是特征：inspect 的体积/面数/包围盒不会变，"
                 "要证据就 view/capture 出图（SaveBMP 会带剖切）。"
                 "reverse=false 切掉基准面法向所指一侧。"
                 "另外它会把这个文档标脏（dirty=true），关件时会问要不要保存——"
                 "纯看图不想留痕就看完 section {remove:true} 再关。")
    }


def _sec_call_create(mv, data) -> bool:
    try:
        return bool(_sec_ole(mv).InvokeTypes(21, 0, 1, (11, 0), ((9, 1),), data))
    except Exception as exc:  # noqa: BLE001
        raise SwError("SECTION_FAILED：CreateSectionView 异常（%s）" % exc)


def _sec_call_remove(mv) -> bool:
    """删剖面视图：True=删掉了，False=本来就没什么可删（实测语义，不是失败）。

    早先按 bool(None)=False 记，把"本来就没有"误读成"删失败"，看过图才确认：
    有剖面时回 True、无剖面时回 False，真假值本身就代表"删掉了没有"。
    """
    try:
        r = _sec_ole(mv).InvokeTypes(22, 0, 1, (11, 0), ())
    except Exception as exc:  # noqa: BLE001
        _sec_log("RemoveSectionView 异常: %s" % exc)
        return False
    return True if r is None else bool(r)


def _redraw(doc):
    for call in (lambda: doc.GraphicsRedraw2(),
                 lambda: _value(doc, "GraphicsRedraw2")):
        try:
            call()
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _require_part_or_assembly(doc):
    try:
        t = _doc_type(doc)
    except Exception:  # noqa: BLE001
        return
    if t == SW_DOC_PART:
        return
    raise SwError("BAD_REQUEST：剖面视图只支持零件/装配（工程图请用 drawing_section）")
