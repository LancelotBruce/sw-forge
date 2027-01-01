# -*- coding: utf-8 -*-
"""paths —— sw-forge 运行期目录与本地配置的统一解析。

对外分发时仓库和文档里不能出现本机盘符路径；所有目录都从两条根推出来：

  SW_FORGE_HOME   代码根（仓库的 sw-forge/ 目录）；默认按本文件位置反推
  SW_FORGE_WORK   数据根；默认 Windows %LOCALAPPDATA%\\sw-forge，
                  其他平台 ~/.local/share/sw-forge

其余目录 = SW_FORGE_WORK 下的固定子目录，可用专门的单项环境变量覆盖：

  用途      子目录        单项环境变量
  out       out           SW_FORGE_OUT_DIR       截图/另存/导出默认落盘
  shots     shots         SW_FORGE_SHOTS_DIR     看板与抓拍
  logs      logs          SW_FORGE_LOG_DIR       操作流水账 + 桥 stderr + MCP 日志
  tests     tests         SW_FORGE_TEST_DIR      开发期测试件
  reclaim   out           SW_FORGE_RECLAIM_DIR   守卫回收前自动落盘

可选配置文件：%APPDATA%\\sw-forge\\config.json（或 SW_FORGE_CONFIG 指定），
键：home / work / python / sw_exe / sw_progid / bridge_port / ffmpeg（以及 out/shots/logs/tests/reclaim 单项覆盖）。

优先级：单项环境变量 > 配置文件 > SW_FORGE_WORK 派生 > 平台默认。
本机如需把数据放别的目录：设 SW_FORGE_WORK=C:/Temp/sw-forge（或跑 install.ps1 -WorkDir 写进配置）。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent   # 仓库: <home>/packages/core/py；装机: node_modules/sw-forge/py


def _expand(raw: str) -> str:
    return os.path.abspath(os.path.expanduser(os.path.expandvars(raw)))


def config_file() -> str:
    """配置文件路径：SW_FORGE_CONFIG > %APPDATA%\\sw-forge\\config.json（或 ~/.config/...）。"""
    raw = os.environ.get("SW_FORGE_CONFIG", "").strip()
    if raw:
        return _expand(raw)
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return os.path.join(base, "sw-forge", "config.json")


_CONFIG = None


def config() -> dict:
    """读配置文件（进程内只读一次）。不存在/坏 JSON 一律当空配置，绝不挡启动。"""
    global _CONFIG
    if _CONFIG is None:
        data = {}
        try:
            path = config_file()
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8-sig") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    data = raw
        except Exception:  # noqa: BLE001
            data = {}
        _CONFIG = data
    return _CONFIG


def reset_cache() -> None:
    """清掉配置缓存（测试/重载用）。"""
    global _CONFIG
    _CONFIG = None


def _cfg_str(key: str) -> str:
    raw = config().get(key)
    return str(raw).strip() if raw not in (None, "") else ""


def _cfg_int(key: str, default: int = 0) -> int:
    raw = _cfg_str(key)
    return int(raw) if raw.isdigit() else default


def home_dir() -> str:
    env = os.environ.get("SW_FORGE_HOME", "").strip()
    if env:
        return _expand(env)
    cfg = _cfg_str("home")
    if cfg:
        return _expand(cfg)
    # 仓库布局 .../sw-forge/packages/core/py → .../sw-forge
    if len(HERE.parents) > 2 and (HERE.parents[2] / "packages").is_dir():
        return str(HERE.parents[2])
    if len(HERE.parents) > 1:
        return str(HERE.parents[1])
    return str(HERE)


def _default_work_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return os.path.join(base, "sw-forge")
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return os.path.join(base, "sw-forge")


def work_dir() -> str:
    env = os.environ.get("SW_FORGE_WORK", "").strip()
    if env:
        return _expand(env)
    cfg = _cfg_str("work")
    if cfg:
        return _expand(cfg)
    return _expand(_default_work_dir())


def sub_dir(name: str, env_var: str = "", cfg_key: str = "") -> str:
    if env_var:
        raw = os.environ.get(env_var, "").strip()
        if raw:
            return _expand(raw)
    if cfg_key:
        raw = _cfg_str(cfg_key)
        if raw:
            return _expand(raw)
    return _expand(os.path.join(work_dir(), name))


def out_dir() -> str:
    return sub_dir("out", "SW_FORGE_OUT_DIR", "out")


def shots_dir() -> str:
    return sub_dir("shots", "SW_FORGE_SHOTS_DIR", "shots")


def logs_dir() -> str:
    return sub_dir("logs", "SW_FORGE_LOG_DIR", "logs")


def tests_dir() -> str:
    return sub_dir("tests", "SW_FORGE_TEST_DIR", "tests")


def reclaim_dir() -> str:
    raw = os.environ.get("SW_FORGE_RECLAIM_DIR", "").strip()
    if raw:
        return _expand(raw)
    cfg = _cfg_str("reclaim")
    if cfg:
        return _expand(cfg)
    return _expand(os.path.join(work_dir(), "out"))


def owned_file() -> str:
    raw = os.environ.get("SW_FORGE_OWNED_FILE", "").strip()
    return _expand(raw) if raw else os.path.join(logs_dir(), "owned-docs.json")


def mcp_log() -> str:
    raw = os.environ.get("SW_FORGE_MCP_LOG", "").strip()
    return _expand(raw) if raw else os.path.join(logs_dir(), "forge_mcp.log")


def scratch_dir() -> str:
    raw = os.environ.get("SW_FORGE_SCRATCH_DIR", "").strip()
    if raw:
        return _expand(raw)
    return os.path.join(tempfile.gettempdir(), "sw-forge-scratch")


def sw_exe() -> str:
    """SW_EXE 环境变量 > 配置 sw_exe > 空（空则交给 sw_com 走注册表/常见路径探测）。"""
    env = os.environ.get("SW_EXE", "").strip()
    if env:
        return env
    cfg = _cfg_str("sw_exe")
    return _expand(cfg) if cfg else ""


def sw_progid() -> str:
    """SW_PROGID 环境变量 > 配置 sw_progid > 默认 SldWorks.Application。"""
    env = os.environ.get("SW_PROGID", "").strip()
    if env:
        return env
    cfg = _cfg_str("sw_progid")
    return cfg or "SldWorks.Application"


def python_exe() -> str:
    env = os.environ.get("SW_FORGE_PYTHON", "").strip()
    if env:
        return env
    cfg = _cfg_str("python")
    return _expand(cfg) if cfg else ""


def bridge_port() -> int:
    return _cfg_int("bridge_port", 0)


def report() -> dict:
    """当前生效的路径与配置来源（/health 与排障用）。"""
    try:
        work = work_dir()
    except Exception:  # noqa: BLE001
        work = ""
    return {
        "config": config_file(),
        "configExists": os.path.isfile(config_file()),
        "home": home_dir(),
        "work": work,
        "out": out_dir(),
        "shots": shots_dir(),
        "logs": logs_dir(),
        "tests": tests_dir(),
        "reclaim": reclaim_dir(),
        "swExe": sw_exe(),
        "swProgid": sw_progid(),
        "python": python_exe(),
    }