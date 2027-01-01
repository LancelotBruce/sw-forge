# -*- coding: utf-8 -*-
"""ForgeDock · 锻坞 —— SW Forge 桌面旁路辅助工具。

启动：pythonw.exe main.py
功能：概览状态、实时日志监控、Bug 上报包、Agent/MCP 接入信息、开发进度、开发者模式与托盘常驻。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
from html import escape as html_escape
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QThreadPool, QRunnable, QObject, Signal, Slot, QSize, QModelIndex, QItemSelectionModel, QAbstractTableModel, QAbstractListModel, QPointF, QRectF
from PySide6.QtGui import QIcon, QPixmap, QFont, QFontMetrics, QColor, QDesktopServices, QAction, QPainter, QPen, QClipboard
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QGridLayout, QFormLayout, QStackedWidget, QScrollArea, QLineEdit,
    QTextEdit, QTextBrowser, QPlainTextEdit, QComboBox, QSpinBox, QCheckBox, QListWidget,
    QListWidgetItem, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QMessageBox, QSystemTrayIcon, QMenu, QStatusBar, QDialog, QDialogButtonBox,
    QSizePolicy, QButtonGroup, QInputDialog, QFileDialog, QProgressBar,
    QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem, QStyledItemDelegate,
    QTableView, QListView,
)
from PySide6.QtCore import QUrl

import actions as action_log
import backend
import devscan
import docklife
import github_auth
import monitor as log_monitor
import regression
import skilltree
import slim_marks
import sysmonitor
import theme
import usagestats
import web_tree
import workstation_guides

APP_DIR = Path(__file__).resolve().parent
ICON_PATH = APP_DIR / "assets" / "forgedock.ico"
PNG_PATH = APP_DIR / "assets" / "forgedock.png"
APP_USER_MODEL_ID = "SWForge.ForgeDock.1"


def _load_app_icon() -> QIcon:
    icon = QIcon()
    if ICON_PATH.is_file():
        icon.addFile(str(ICON_PATH))
    if PNG_PATH.is_file():
        pix = QPixmap(str(PNG_PATH))
        if not pix.isNull():
            for size in (16, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    return icon


def _set_windows_app_id():
    """让 Windows 任务栏使用 ForgeDock 自己的图标/分组，而不是 pythonw.exe 的图标。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:  # noqa: BLE001
        pass
PAGE_META = [
    ("开始", "下载仓库、检查就绪状态"),
    ("Bug 上报", "生成并发送脱敏报告"),
    ("日志监控", "实时监控桥、SolidWorks 与 Agent 日志"),
    ("Agent 切换", "查看 MCP 占用并切换 Agent"),
    ("开发进度", "SW Forge 能力与架构分层"),
    ("设置与关于", "环境路径、版本与更新"),
]
DEV_PAGE_META = ("开发者", "本地工具扫描与云端对比")
# 日志页/动作流只保留最近 N 行可见控件，避免每次刷新创建数千个 QWidget item。
LOG_VISIBLE_ROWS = 200
ACTION_VISIBLE_ROWS = 200
LOG_UI_DEBOUNCE_MS = 250
ACTION_REBUILD_DEBOUNCE_MS = 250
PRESETS = [
    ("status · 当前文档状态", "status", "{}"),
    ("selftest · 端到端自检", "selftest", "{}"),
    ("health_check · 只读诊断", "health_check", "{}"),
    ("recover · 安全恢复 dry-run", "recover", '{\n  "dry_run": true\n}'),
    ("census · 文档清点", "census", "{}"),
    ("bug_report · 查看历史报告", "bug_report", '{\n  "action": "list"\n}'),
]


class WorkerSignals(QObject):
    done = Signal(object)
    error = Signal(str)
    finished = Signal()


class ProgressBus(QObject):
    progress = Signal(object)


class Worker(QRunnable):
    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()
        self.setAutoDelete(True)

    @Slot()
    def run(self):
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # noqa: BLE001
            try:
                self.signals.error.emit("%s: %s" % (type(exc).__name__, exc))
            except RuntimeError:
                pass  # 窗口关闭后底层 QObject 已删除
        else:
            try:
                self.signals.done.emit(result)
            except RuntimeError:
                pass
        finally:
            try:
                self.signals.finished.emit()
            except RuntimeError:
                pass


@lru_cache(maxsize=8192)
def _log_event_key_cached(source, t, level, op, code, text) -> str:
    raw = "\x1f".join([source, t, level, op, code, text])
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:24]


def _muted(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    lbl.setWordWrap(True)
    return lbl


def _section_title(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("sectionTitle")
    return lbl


def _button(text: str, *, primary: bool = False, ghost: bool = False,
            danger: bool = False, tip: str = "") -> QPushButton:
    btn = QPushButton(text)
    if primary:
        btn.setObjectName("primary")
    elif ghost:
        btn.setObjectName("ghost")
    elif danger:
        btn.setObjectName("danger")
    if tip:
        btn.setToolTip(tip)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setMinimumHeight(34)
    return btn


class StatCard(QFrame):
    def __init__(self, title: str, accent: str):
        super().__init__()
        self.setObjectName("statCard")
        self.setMinimumHeight(104)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        dot = QLabel("●")
        dot.setStyleSheet("color: %s; font-size: 11px;" % accent)
        top.addWidget(dot)
        title_lbl = QLabel(title)
        title_lbl.setObjectName("muted")
        top.addWidget(title_lbl)
        top.addStretch(1)
        layout.addLayout(top)
        self.value_label = QLabel("—")
        self.value_label.setStyleSheet("font-size: 21px; font-weight: 800; color: #FFFFFF;")
        layout.addWidget(self.value_label)
        self.sub_label = QLabel("等待刷新")
        self.sub_label.setObjectName("muted")
        self.sub_label.setWordWrap(True)
        layout.addWidget(self.sub_label)
        layout.addStretch(1)

    def set_state(self, value: str, sub: str, tone: str = "muted"):
        color = {
            "ok": theme.COLORS["ok"],
            "warn": theme.COLORS["warn"],
            "err": theme.COLORS["err"],
            "accent": theme.COLORS["accent"],
            "purple": theme.COLORS["purple"],
            "muted": "#C9D6E8",
        }.get(tone, "#C9D6E8")
        self.value_label.setText(value)
        self.value_label.setStyleSheet("font-size: 21px; font-weight: 800; color: %s;" % color)
        self.sub_label.setText(sub)


class TextDialog(QDialog):
    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setObjectName("consoleOut")
        self.view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.view.setPlainText(text)
        layout.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        copy_btn = _button("复制")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.view.toPlainText()))
        close_btn = _button("关闭", primary=True)
        close_btn.clicked.connect(self.accept)
        row.addWidget(copy_btn)
        row.addWidget(close_btn)
        layout.addLayout(row)


class RepoDownloadDialog(QDialog):
    """下载仓库内容前弹窗：确认/修改保存路径。"""

    def __init__(self, parent, current_path: str, default_path: str):
        super().__init__(parent)
        self.setWindowTitle("下载仓库内容")
        self.setModal(True)
        self.resize(640, 230)
        self._default_path = str(default_path or "")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(_section_title("下载仓库内容"))
        layout.addWidget(_muted(
            "将从 GitHub 仓库 %s 下载 main 分支源码 ZIP，并解压为「%s」文件夹。"
            % (backend.GITHUB_REPO, backend.DEFAULT_DOWNLOAD_REPO_NAME)))
        path_row = QHBoxLayout()
        self.path_edit = QLineEdit(str(current_path or default_path or ""))
        self.path_edit.setPlaceholderText(default_path)
        self.path_edit.setClearButtonEnabled(True)
        browse_btn = _button("浏览…", ghost=True)
        browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse_btn)
        layout.addLayout(path_row)
        layout.addWidget(_muted(
            "默认路径：%s（Dock 安装目录下的「%s」）"
            % (default_path, backend.DEFAULT_DOWNLOAD_DIRNAME)))
        layout.addWidget(_muted(
            "确认后保存路径并开始下载；如果目标目录已存在，会先询问是否覆盖。"))
        row = QHBoxLayout()
        row.addStretch(1)
        cancel_btn = _button("取消", ghost=True)
        cancel_btn.clicked.connect(self.reject)
        self.download_btn = _button("下载", primary=True)
        self.download_btn.clicked.connect(self.accept)
        row.addWidget(cancel_btn)
        row.addWidget(self.download_btn)
        layout.addLayout(row)

    def _browse(self):
        current = self.path_edit.text().strip() or self._default_path
        chosen = QFileDialog.getExistingDirectory(self, "选择仓库下载路径", current)
        if chosen:
            self.path_edit.setText(chosen)

    def selected_path(self) -> str:
        text = self.path_edit.text().strip()
        return text or self._default_path


class GitHubDeviceLoginDialog(QDialog):
    """GitHub OAuth Device Flow 登录窗口。

    只负责一次 GitHub 身份登录；授权成功后把 token 与用户信息交给回调。
    轮询在后台线程执行，网络波动不会卡住界面。
    """

    def __init__(self, parent, client_id: str, on_success):
        super().__init__(parent)
        self.setWindowTitle("GitHub 身份登录")
        self.setModal(True)
        self.resize(540, 380)
        self._client_id = str(client_id or "").strip()
        self._on_success = on_success
        self._workers = set()
        self._closed = False
        self._polling = False
        self._poll_errors = 0
        self._device_code = ""
        self._user_code = ""
        self._verification_uri = github_auth.DEVICE_VERIFY_URL
        self._interval_ms = 5000
        self._expires_at = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        title = QLabel("GitHub 身份登录")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        layout.addWidget(_muted(
            "ForgeDock 使用 GitHub Device Flow 完成身份登录。"
            "只保存公开的 client_id，不会接触你的 GitHub 密码。"))

        code_card = QFrame()
        code_card.setObjectName("card")
        cv = QVBoxLayout(code_card)
        cv.setContentsMargins(14, 12, 14, 12)
        cv.setSpacing(6)
        self._code_hint = _muted("正在向 GitHub 申请设备码…")
        cv.addWidget(self._code_hint)
        self._code_label = QLabel("—")
        self._code_label.setStyleSheet(
            "font-size: 28px; font-weight: 800; letter-spacing: 4px; color: #FFFFFF;")
        self._code_label.setAlignment(Qt.AlignCenter)
        self._code_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cv.addWidget(self._code_label)
        layout.addWidget(code_card)

        self._status_label = _muted("请稍候…")
        layout.addWidget(self._status_label)

        row = QHBoxLayout()
        self._copy_btn = _button("复制设备码", ghost=True)
        self._copy_btn.clicked.connect(self._copy_code)
        self._copy_btn.setEnabled(False)
        self._open_btn = _button("打开 GitHub 登录页", primary=True)
        self._open_btn.clicked.connect(self._open_browser)
        self._open_btn.setEnabled(False)
        row.addWidget(self._copy_btn)
        row.addWidget(self._open_btn)
        row.addStretch(1)
        layout.addLayout(row)

        bottom = QHBoxLayout()
        self._retry_btn = _button("重新获取设备码")
        self._retry_btn.clicked.connect(self._start)
        self._retry_btn.hide()
        bottom.addWidget(self._retry_btn)
        bottom.addStretch(1)
        cancel_btn = _button("取消", ghost=True)
        cancel_btn.clicked.connect(self.reject)
        bottom.addWidget(cancel_btn)
        layout.addLayout(bottom)

        QTimer.singleShot(0, self._start)

    # ------------------------------------------------------------ threading
    def _run(self, fn, on_done, on_error):
        worker = Worker(fn)
        worker.signals.done.connect(on_done)
        worker.signals.error.connect(on_error)
        worker.signals.finished.connect(lambda w=worker: self._workers.discard(w))
        self._workers.add(worker)
        QThreadPool.globalInstance().start(worker)

    @staticmethod
    def _safe(fn):
        try:
            return {"ok": True, "data": fn()}
        except github_auth.GitHubAuthError as exc:
            return {"ok": False, "code": exc.code, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "code": "error", "message": "%s: %s" % (type(exc).__name__, exc)}

    # ------------------------------------------------------------ flow
    def _start(self):
        if self._closed:
            return
        self._timer.stop()
        self._polling = False
        self._poll_errors = 0
        self._device_code = ""
        self._user_code = ""
        self._code_label.setText("—")
        self._code_label.setStyleSheet(
            "font-size: 28px; font-weight: 800; letter-spacing: 4px; color: #FFFFFF;")
        self._code_hint.setText("正在向 GitHub 申请设备码…")
        self._status_label.setStyleSheet("")
        self._status_label.setText("正在连接 GitHub…")
        self._copy_btn.setEnabled(False)
        self._open_btn.setEnabled(False)
        self._retry_btn.hide()

        def work():
            return self._safe(lambda: github_auth.start_device_flow(self._client_id))

        self._run(work, self._on_started, self._on_worker_error)

    def _on_started(self, result: dict):
        if self._closed:
            return
        if not isinstance(result, dict) or not result.get("ok"):
            self._fail(str((result or {}).get("message") or "获取 GitHub 设备码失败"))
            return
        data = result.get("data") or {}
        self._device_code = str(data.get("device_code") or "")
        self._user_code = str(data.get("user_code") or "")
        self._verification_uri = str(data.get("verification_uri") or github_auth.DEVICE_VERIFY_URL)
        try:
            self._interval_ms = max(5, int(data.get("interval") or 5)) * 1000
        except (TypeError, ValueError):
            self._interval_ms = 5000
        try:
            expires_in = max(60, int(data.get("expires_in") or 900))
        except (TypeError, ValueError):
            expires_in = 900
        self._expires_at = time.time() + expires_in
        self._code_label.setText(self._user_code or "—")
        self._code_hint.setText("在 GitHub 设备登录页输入下面的代码：")
        self._status_label.setText("已打开 GitHub 登录页；等待你输入设备码并确认授权…")
        self._copy_btn.setEnabled(bool(self._user_code))
        self._open_btn.setEnabled(True)
        self._timer.start(self._interval_ms)
        QTimer.singleShot(120, self._open_browser)

    def _open_browser(self):
        if self._closed:
            return
        if not QDesktopServices.openUrl(QUrl(self._verification_uri)):
            self._status_label.setText(
                "无法自动打开浏览器，请手动访问 %s 并输入设备码。" % self._verification_uri)

    def _copy_code(self):
        if self._user_code:
            QApplication.clipboard().setText(self._user_code)
            self._status_label.setText("设备码已复制到剪贴板。")

    def _poll(self):
        if self._closed or self._polling or not self._device_code:
            return
        if self._expires_at and time.time() > self._expires_at:
            self._fail("设备码已过期，请点击“重新获取设备码”。")
            return
        self._polling = True
        self._status_label.setText("等待 GitHub 授权确认…")

        def work():
            return self._safe(lambda: github_auth.poll_device_token(self._client_id, self._device_code))

        self._run(work, self._on_poll, self._on_worker_error)

    def _on_poll(self, result: dict):
        self._polling = False
        if self._closed:
            return
        if not isinstance(result, dict) or not result.get("ok"):
            self._on_network_issue(str((result or {}).get("message") or "连接 GitHub 失败"))
            return
        self._poll_errors = 0
        data = result.get("data") or {}
        token = str(data.get("access_token") or "")
        err = str(data.get("error") or "")
        if token:
            self._timer.stop()
            scopes = str(data.get("scope") or github_auth.DEFAULT_SCOPE)
            self._status_label.setText("GitHub 已授权，正在读取账号信息…")
            self._code_hint.setText("授权成功，正在完成登录…")

            def work():
                return self._safe(lambda: github_auth.fetch_user(token))

            self._run(work, lambda user_res: self._on_user(user_res, token, scopes),
                      self._on_worker_error)
            return
        if err == "authorization_pending":
            self._status_label.setText("尚未在 GitHub 确认，继续等待…")
        elif err == "slow_down":
            self._interval_ms += 5000
            self._timer.setInterval(self._interval_ms)
            self._status_label.setText("GitHub 要求放慢轮询，已自动调整等待间隔…")
        elif err == "expired_token":
            self._fail("设备码已过期，请点击“重新获取设备码”。")
        elif err == "access_denied":
            self._fail("你在 GitHub 上拒绝了授权。")
        else:
            self._fail("GitHub 返回错误：%s" % (data.get("error_description") or err or "未知错误"))

    def _on_worker_error(self, message: str):
        self._polling = False
        if self._closed:
            return
        self._on_network_issue(str(message))

    def _on_network_issue(self, message: str):
        self._poll_errors += 1
        if self._poll_errors >= 4:
            self._fail("连接 GitHub 失败：%s" % message)
            return
        self._status_label.setText(
            "网络波动，稍后自动重试（%d/4）：%s" % (self._poll_errors, message[:100]))

    def _on_user(self, result: dict, token: str, scopes: str):
        if self._closed:
            return
        if not isinstance(result, dict) or not result.get("ok"):
            self._fail("读取 GitHub 身份失败：%s" % ((result or {}).get("message") or "未知错误"))
            return
        user = result.get("data") or {}
        try:
            self._on_success(token, user, scopes)
        except Exception as exc:  # noqa: BLE001
            self._fail("保存 GitHub 登录状态失败：%s" % exc)
            return
        self.accept()

    def _fail(self, message: str):
        self._timer.stop()
        self._polling = False
        self._status_label.setStyleSheet("color: %s;" % theme.COLORS["err"])
        self._status_label.setText(message)
        self._retry_btn.show()

    def done(self, result):
        self._closed = True
        self._timer.stop()
        super().done(result)


class ActionItemDelegate(QStyledItemDelegate):
    """为错误/告警/执行中动作绘制整行底色和左侧色条，便于快速扫视。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._size_cache: dict[tuple, QSize] = {}

    def sizeHint(self, option, index):
        text = str(index.data(Qt.DisplayRole) or "")
        view = self.parent()
        try:
            width = max(200, int(view.viewport().width()) - 36)
        except Exception:  # noqa: BLE001
            width = max(200, int(option.rect.width()) - 36)
        font = index.data(Qt.FontRole)
        bold = bool(font.bold()) if isinstance(font, QFont) else False
        if len(self._size_cache) > 2048:
            self._size_cache.clear()
        key = (width, text, bold)
        cached = self._size_cache.get(key)
        if cached is not None:
            return cached
        metrics = QFontMetrics(font) if isinstance(font, QFont) else option.fontMetrics
        bounds = metrics.boundingRect(0, 0, width, 10000, Qt.TextWordWrap, text)
        size = QSize(width, max(30, bounds.height() + 12))
        self._size_cache[key] = size
        return size

    def paint(self, painter, option, index):
        severity = str(index.data(Qt.UserRole + 1) or "")
        palette = {
            "error": (theme.COLORS.get("errBg", "#2A1620"), theme.COLORS.get("err", "#FF5C6C")),
            "warn": (theme.COLORS.get("warnBg", "#2B2414"), theme.COLORS.get("warn", "#F5C451")),
            "running": (theme.COLORS.get("runningBg", "#16243A"), theme.COLORS.get("accent", "#4DA3FF")),
        }
        bg, accent = palette.get(severity, ("", ""))
        if bg:
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, True)
            rect = option.rect.adjusted(2, 1, -2, -1)
            painter.setPen(QPen(QColor(accent), 1))
            painter.setBrush(QColor(bg))
            painter.drawRoundedRect(rect, 8, 8)
            bar = rect.adjusted(4, 6, 0, -6)
            bar.setWidth(4)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(accent))
            painter.drawRoundedRect(bar, 2, 2)
            painter.restore()
        super().paint(painter, option, index)


def _find_suffix_prefix_overlap(old_ids: list, new_ids: list):
    """找 old_ids[k:] == new_ids[:len(old)-k] 的最小 k；用于列表增量同步。"""
    old_n = len(old_ids)
    new_n = len(new_ids)
    for k in range(0, old_n + 1):
        keep = old_n - k
        if keep > new_n:
            continue
        if old_ids[k:] == new_ids[:keep]:
            return k
    return None


def _emit_rows_changed(model, rows: list[int]):
    """合并通知连续变化行，避免逐行 dataChanged 风暴。"""
    if not rows:
        return
    ordered = sorted(set(rows))
    last_col = max(0, model.columnCount() - 1)
    start = prev = ordered[0]
    for row in ordered[1:]:
        if row == prev + 1:
            prev = row
            continue
        model.dataChanged.emit(model.index(start, 0), model.index(prev, last_col))
        start = prev = row
    model.dataChanged.emit(model.index(start, 0), model.index(prev, last_col))


class LogTableModel(QAbstractTableModel):
    """日志表模型：QTableView 虚拟化绘制，刷新时只增量增删/标脏变化行。"""

    HEADERS = ("选", "时间", "级别", "来源", "事件")

    def __init__(self, parent=None, key_fn=None):
        super().__init__(parent)
        self._events: list[dict] = []
        self._keys: list[str] = []
        self._ids: list = []
        self._states: list[tuple] = []
        self._show_multi = False
        self._checked_seqs: set = set()
        self._read_keys: dict = {}
        self._key_fn = key_fn or (lambda _ev: "")
        self._bold_font = QFont(QApplication.font())
        self._bold_font.setBold(True)
        c = theme.COLORS
        self._colors = {
            "error": QColor(c["err"]),
            "guard": QColor(c["warn"]),
            "warn": QColor(c["warn"]),
            "read": QColor("#5F718F"),
        }

    checkedChanged = Signal()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._events)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 5

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def _row_identity(self, ev: dict, key: str):
        seq = ev.get("seq")
        return seq if seq is not None else key

    def _state(self, ev: dict, key: str) -> tuple:
        return (
            id(ev),
            key in self._read_keys,
            ev.get("seq") in self._checked_seqs,
            self._show_multi,
        )

    def _assign_all(self, events, keys, ids, states):
        self._events = list(events)
        self._keys = list(keys)
        self._ids = list(ids)
        self._states = list(states)

    def set_events(self, events, *, show_multi: bool, checked_seqs: set, read_keys: dict):
        new_events = list(events or [])
        self._show_multi = bool(show_multi)
        self._checked_seqs = checked_seqs
        self._read_keys = read_keys
        new_keys = [self._key_fn(ev) for ev in new_events]
        new_states = [self._state(ev, key) for ev, key in zip(new_events, new_keys)]
        new_ids = [self._row_identity(ev, key) for ev, key in zip(new_events, new_keys)]
        old_n = len(self._events)
        new_n = len(new_events)
        if old_n == 0:
            if new_n == 0:
                return
            self.beginInsertRows(QModelIndex(), 0, new_n - 1)
            self._assign_all(new_events, new_keys, new_ids, new_states)
            self.endInsertRows()
            return
        k = _find_suffix_prefix_overlap(self._ids, new_ids)
        if k is None:
            self.beginResetModel()
            self._assign_all(new_events, new_keys, new_ids, new_states)
            self.endResetModel()
            return
        keep = old_n - k
        if k:
            self.beginRemoveRows(QModelIndex(), 0, k - 1)
            del self._events[:k]
            del self._keys[:k]
            del self._ids[:k]
            del self._states[:k]
            self.endRemoveRows()
        changed: list[int] = []
        for i in range(keep):
            if self._states[i] != new_states[i]:
                changed.append(i)
            self._events[i] = new_events[i]
            self._keys[i] = new_keys[i]
            self._ids[i] = new_ids[i]
            self._states[i] = new_states[i]
        if new_n > keep:
            self.beginInsertRows(QModelIndex(), keep, new_n - 1)
            self._events.extend(new_events[keep:])
            self._keys.extend(new_keys[keep:])
            self._ids.extend(new_ids[keep:])
            self._states.extend(new_states[keep:])
            self.endInsertRows()
        _emit_rows_changed(self, changed)

    def refresh_roles(self, rows=None):
        if not self._events:
            return
        if rows is None:
            targets = list(range(len(self._events)))
        else:
            targets = [r for r in rows if 0 <= r < len(self._events)]
        changed = []
        for r in targets:
            st = self._state(self._events[r], self._keys[r])
            if st != self._states[r] or rows is None:
                self._states[r] = st
                changed.append(r)
        _emit_rows_changed(self, changed)

    def clear(self):
        if not self._events:
            return
        self.beginResetModel()
        self._assign_all([], [], [], [])
        self.endResetModel()

    def event_at(self, row: int):
        if 0 <= row < len(self._events):
            return self._events[row]
        return None

    def display_text(self, row: int, col: int) -> str:
        if not (0 <= row < len(self._events)) or col < 1:
            return ""
        return str(self.data(self.index(row, col), Qt.DisplayRole) or "")

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if not (0 <= row < len(self._events)) or not (0 <= col < 5):
            return None
        ev = self._events[row]
        if role == Qt.UserRole:
            return ev if col == 1 else None
        if role == Qt.DisplayRole:
            if col == 0:
                return ""
            t = str(ev.get("t") or "")
            lvl = ev.get("level") or "info"
            if col == 1:
                return t[5:19] if len(t) >= 19 else t
            if col == 2:
                return log_monitor.LEVEL_LABELS.get(lvl, lvl)
            if col == 3:
                return str(ev.get("sourceLabel") or ev.get("source") or "")
            return str(ev.get("text") or "")
        if role == Qt.CheckStateRole and col == 0 and self._show_multi:
            return Qt.Checked if ev.get("seq") in self._checked_seqs else Qt.Unchecked
        if role == Qt.ToolTipRole:
            if col == 0:
                return "勾选后可合并生成一份 Bug 报告"
            text = str(ev.get("text") or "")
            is_read = self._keys[row] in self._read_keys
            state_tip = "已读（可点“清除已读”移除）" if is_read else "未读（点击该行即标记为已读）"
            device_tip = ""
            if isinstance(ev.get("device"), dict):
                device_tip = "\n设备状态：" + sysmonitor.format_device_line(ev.get("device"))
            return str(ev.get("raw") or text) + device_tip + "\n状态：" + state_tip
        if role == Qt.ForegroundRole:
            if col == 0:
                return None
            if self._keys[row] in self._read_keys:
                return self._colors["read"]
            lvl = ev.get("level") or "info"
            if lvl in ("error", "guard", "warn") and col in (1, 2):
                return self._colors.get(lvl)
            return None
        if role == Qt.FontRole:
            lvl = ev.get("level") or "info"
            if (col >= 1 and lvl in ("error", "warn")
                    and self._keys[row] not in self._read_keys):
                return self._bold_font
            return None
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0 and self._show_multi:
            flags |= Qt.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.EditRole):
        if (role == Qt.CheckStateRole and index.isValid()
                and index.column() == 0 and self._show_multi):
            row = index.row()
            if not (0 <= row < len(self._events)):
                return False
            ev = self._events[row]
            seq = ev.get("seq")
            if seq is None:
                return False
            if value == Qt.Checked or value == 2:
                self._checked_seqs.add(seq)
            else:
                self._checked_seqs.discard(seq)
            self._states[row] = self._state(ev, self._keys[row])
            self.dataChanged.emit(index, index, [Qt.CheckStateRole])
            self.checkedChanged.emit()
            return True
        return False


class ActionListModel(QAbstractListModel):
    """动作流模型：QListView 虚拟化绘制，按动作 id 增量更新变化行。"""

    def __init__(self, formatter, parent=None):
        super().__init__(parent)
        self._formatter = formatter
        self._rows: list[dict] = []
        self._ids: list = []
        self._bold_font = QFont(QApplication.font())
        self._bold_font.setBold(True)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 1

    def _prepare(self, action: dict) -> dict:
        status = action.get("status")
        severity = action_log.action_severity(action)
        if severity == "error":
            color = theme.COLORS["err"]
        elif severity == "warn":
            color = theme.COLORS["warn"]
        elif severity == "running":
            color = theme.COLORS["accent"]
        elif severity == "readonly":
            color = theme.COLORS["muted"]
        else:
            color = theme.COLORS["text"]
        text = self._formatter(action)
        tip = action_log.action_display_line(action)
        if action.get("message"):
            tip += "\n" + str(action.get("message"))
        if action.get("alertSummary"):
            tip += "\n伴随告警：" + str(action.get("alertSummary"))
        bold = severity in ("error", "warn", "running") or (
            status == "ok" and not action.get("readOnly"))
        return {
            "action": action,
            "id": action.get("id"),
            "text": text,
            "tip": tip,
            "severity": severity,
            "color": QColor(color),
            "bold": bool(bold),
            "sig": (text, tip, severity, color, bool(bold)),
        }

    def _assign_all(self, prepared):
        self._rows = list(prepared)
        self._ids = [rec["id"] for rec in self._rows]

    def set_actions(self, actions):
        prepared = [self._prepare(a) for a in (actions or [])]
        new_ids = [rec["id"] for rec in prepared]
        old_n = len(self._rows)
        new_n = len(prepared)
        if old_n == 0:
            if new_n == 0:
                return
            self.beginInsertRows(QModelIndex(), 0, new_n - 1)
            self._assign_all(prepared)
            self.endInsertRows()
            return
        k = _find_suffix_prefix_overlap(self._ids, new_ids)
        if k is None:
            self.beginResetModel()
            self._assign_all(prepared)
            self.endResetModel()
            return
        keep = old_n - k
        if k:
            self.beginRemoveRows(QModelIndex(), 0, k - 1)
            del self._rows[:k]
            del self._ids[:k]
            self.endRemoveRows()
        changed = []
        for i in range(keep):
            if self._rows[i]["sig"] != prepared[i]["sig"]:
                changed.append(i)
            self._rows[i] = prepared[i]
            self._ids[i] = new_ids[i]
        if new_n > keep:
            self.beginInsertRows(QModelIndex(), keep, new_n - 1)
            self._rows.extend(prepared[keep:])
            self._ids.extend(new_ids[keep:])
            self.endInsertRows()
        _emit_rows_changed(self, changed)

    def clear(self):
        if not self._rows:
            return
        self.beginResetModel()
        self._assign_all([])
        self.endResetModel()

    def action_at(self, row: int):
        if 0 <= row < len(self._rows):
            return self._rows[row]["action"]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if not (0 <= row < len(self._rows)):
            return None
        rec = self._rows[row]
        if role == Qt.DisplayRole:
            return rec["text"]
        if role == Qt.UserRole:
            return rec["action"]
        if role == Qt.UserRole + 1:
            return rec["severity"]
        if role == Qt.ToolTipRole:
            return rec["tip"]
        if role == Qt.ForegroundRole:
            return rec["color"]
        if role == Qt.FontRole:
            return self._bold_font if rec["bold"] else None
        return None


def _format_duration_ms(ms) -> str:
    if not isinstance(ms, (int, float)):
        return ""
    if ms < 1000:
        return "%d ms" % int(round(ms))
    if ms < 60000:
        return "%.1f s" % (ms / 1000.0)
    return "%dm%02ds" % (int(ms // 60000), int((ms % 60000) // 1000))


def _compact_action_status(action: dict) -> str:
    """动作列表里只留短状态，完整状态与说明放动作详情。"""
    status = str(action.get("status") or "").strip().lower()
    status_label = str(action.get("statusLabel") or "").strip()
    alerts = action.get("alerts") or []
    if alerts:
        base = str(action.get("opStatusLabel") or "成功").strip()
        labels: list[str] = []
        for alert in alerts:
            label = str(alert.get("label") or "告警").strip()
            if label and label not in labels:
                labels.append(label)
        alert_text = "/".join(labels[:2]) if labels else "告警"
        if len(alerts) > 1:
            alert_text += "×%d" % len(alerts)
        return (base + " · " if base else "") + alert_text
    if status == "running":
        return "未返回"
    if status == "ok":
        return "成功"
    if status in ("failed", "guarded", "rolled_back", "warn", "error"):
        return status_label or {
            "failed": "失败", "guarded": "已拦截", "rolled_back": "已回滚",
            "warn": "告警", "error": "错误",
        }.get(status, status)
    return status_label or status


class KeyedTableModel(QAbstractTableModel):
    """只读小表模型：QTableView 虚拟化绘制，按主键和内容增量刷新。"""

    def __init__(self, headers, prepare, parent=None):
        super().__init__(parent)
        self._headers = list(headers)
        self._prepare = prepare
        self._rows: list[dict] = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if (orientation == Qt.Horizontal and role == Qt.DisplayRole
                and 0 <= section < len(self._headers)):
            return self._headers[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if col < 0 or col >= len(row["cells"]):
            return None
        cell = row["cells"][col]
        if role in (Qt.DisplayRole, Qt.EditRole):
            return cell.get("text", "")
        if role == Qt.TextAlignmentRole:
            return cell.get("align")
        if role == Qt.ForegroundRole:
            color = cell.get("color")
            return QColor(color) if color else None
        if role == Qt.ToolTipRole:
            return cell.get("tip") or None
        return None

    def set_rows(self, rows):
        built = []
        for raw in rows or []:
            key, cells = self._prepare(raw if isinstance(raw, dict) else {})
            norm = []
            for cell in cells or []:
                norm.append({
                    "text": str(cell.get("text") or ""),
                    "align": cell.get("align"),
                    "color": str(cell.get("color") or ""),
                    "tip": str(cell.get("tip") or ""),
                })
            sig = tuple((c["text"], c["align"], c["color"], c["tip"]) for c in norm)
            built.append({"key": str(key), "cells": norm, "sig": sig})
        old = self._rows
        if not old:
            if not built:
                return
            self.beginInsertRows(QModelIndex(), 0, len(built) - 1)
            self._rows = built
            self.endInsertRows()
            return
        if not built:
            self.beginRemoveRows(QModelIndex(), 0, len(old) - 1)
            self._rows = []
            self.endRemoveRows()
            return
        if len(old) == len(built) and all(o["key"] == b["key"] for o, b in zip(old, built)):
            changed = [i for i, (o, b) in enumerate(zip(old, built)) if o["sig"] != b["sig"]]
            if not changed:
                return
            self._rows = built
            last_col = max(0, len(self._headers) - 1)
            for i in changed:
                self.dataChanged.emit(self.index(i, 0), self.index(i, last_col))
            return
        self.beginResetModel()
        self._rows = built
        self.endResetModel()


def _prepare_usage_table_row(row: dict):
    exposure = str(row.get("exposure") or "unknown")
    exposure_colors = {
        "tool": theme.COLORS["accent2"],
        "op_only": theme.COLORS["warn"],
        "gateway": theme.COLORS["purple"],
        "unknown": theme.COLORS["muted"],
    }
    name = str(row.get("name") or "")
    cells = [
        {"text": name},
        {"text": str(row.get("exposureLabel") or exposure),
         "align": Qt.AlignCenter,
         "color": exposure_colors.get(exposure, theme.COLORS["muted"])},
        {"text": str(row.get("count") or 0),
         "align": Qt.AlignCenter,
         "color": theme.COLORS["ok"]},
        {"text": str(row.get("last") or "—")},
    ]
    return name, cells


def _prepare_dev_fail_table_row(row: dict):
    name = str(row.get("name") or "")
    last = str(row.get("last") or "") or "—"
    code = str(row.get("code") or "UNKNOWN")
    msg = str(row.get("msg") or "") or "—"
    tip = "最近失败：%s\n错误码：%s\n%s" % (last, code, msg)
    cells = [
        {"text": name, "tip": tip},
        {"text": str(row.get("count") or 0), "align": Qt.AlignCenter,
         "color": theme.COLORS["warn"], "tip": tip},
        {"text": code, "align": Qt.AlignCenter,
         "color": theme.COLORS["warn"], "tip": tip},
        {"text": last, "tip": tip},
        {"text": msg, "tip": tip},
    ]
    return name, cells


def _format_action_device_brief(action: dict) -> str:
    """动作行里的紧凑设备状态：优先显示开始→返回变化。"""
    if not isinstance(action, dict):
        return ""
    start = action.get("deviceStart") if isinstance(action.get("deviceStart"), dict) else None
    end = action.get("deviceEnd") if isinstance(action.get("deviceEnd"), dict) else None
    if end is None and isinstance(action.get("device"), dict):
        end = action.get("device")
    if not start and not end:
        return ""

    def _sw_parts(dev):
        sw = (dev or {}).get("sw") or {}
        if not sw.get("running"):
            return "未运行", None
        mem = sw.get("privateMB")
        if not isinstance(mem, (int, float)):
            mem = sw.get("memMB")
        cpu = sw.get("cpuPct")
        mem_text = ("%.0fMB" % float(mem)) if isinstance(mem, (int, float)) else "—"
        cpu_text = ("%.1f%%" % float(cpu)) if isinstance(cpu, (int, float)) else None
        return mem_text, cpu_text

    if start and end and start.get("ts") != end.get("ts"):
        sm, sc = _sw_parts(start)
        em, ec = _sw_parts(end)
        if sm == "未运行" and em == "未运行":
            return "SW 未运行"
        mem_text = sm if sm == em else "%s→%s" % (sm, em)
        if sc is not None or ec is not None:
            if sc == ec:
                cpu_text = sc or "—"
            else:
                cpu_text = "%s→%s" % (sc or "—", ec or "—")
            return "SW %s · CPU %s" % (mem_text, cpu_text)
        return "SW %s" % mem_text
    dev = end or start
    mem_text, cpu_text = _sw_parts(dev)
    if mem_text == "未运行":
        return "SW 未运行"
    if cpu_text is not None:
        return "SW %s · CPU %s" % (mem_text, cpu_text)
    return "SW %s" % mem_text


class SysResourceChart(QWidget):
    """12 小时资源曲线：SW 私有内存（主，左轴）、工作集（辅，左轴）与 CPU（%，右轴）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._samples: list[dict] = []
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_samples(self, samples):
        self._samples = list(samples or [])
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        c = theme.COLORS
        rect = self.rect()
        painter.fillRect(rect, QColor(c["input"]))
        painter.setPen(QPen(QColor(c["border"]), 1))
        painter.drawRect(rect.adjusted(0, 0, -1, -1))

        plot = QRectF(58, 34, max(10, rect.width() - 112), max(10, rect.height() - 68))
        now = time.time()
        start = now - sysmonitor.WINDOW_HOURS * 3600.0
        end = now
        span = max(1.0, end - start)
        rows = []
        for row in self._samples:
            try:
                ts = float(row.get("ts"))
            except (TypeError, ValueError):
                continue
            if start <= ts <= end:
                rows.append((ts, row))
        running = [(ts, row) for ts, row in rows if (row.get("sw") or {}).get("running")]
        if not running:
            painter.setPen(QPen(QColor(c["muted"]), 1))
            painter.drawText(plot, Qt.AlignCenter, "等待 SolidWorks 资源采样…")
            return

        # 背景网格与时间刻度（每 3 小时一条）。
        grid_pen = QPen(QColor(c["border"]), 1, Qt.DotLine)
        text_pen = QPen(QColor(c["muted"]), 1)
        for i in range(5):
            x = plot.left() + plot.width() * i / 4.0
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            t = time.strftime("%H:%M", time.localtime(start + span * i / 4.0))
            painter.setPen(text_pen)
            painter.drawText(QRectF(x - 28, plot.bottom() + 5, 56, 18), Qt.AlignCenter, t)

        def _mem_pair(sw):
            priv = sw.get("privateMB")
            ws = sw.get("memMB")
            if not isinstance(priv, (int, float)):
                priv = ws if isinstance(ws, (int, float)) else 0.0
            if not isinstance(ws, (int, float)):
                ws = priv
            return float(priv or 0.0), float(ws or 0.0)

        max_mem = 0.0
        for _ts, row in running:
            priv, ws = _mem_pair(row.get("sw") or {})
            max_mem = max(max_mem, priv, ws)
        max_mem = max(256.0, math.ceil(max_mem / 256.0) * 256.0)
        for i in range(5):
            frac = i / 4.0
            y = plot.bottom() - plot.height() * frac
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(text_pen)
            painter.drawText(QRectF(0, y - 9, plot.left() - 6, 18), Qt.AlignRight | Qt.AlignVCenter,
                             "%d MB" % int(max_mem * frac))
            painter.drawText(QRectF(plot.right() + 6, y - 9, 44, 18), Qt.AlignLeft | Qt.AlignVCenter,
                             "%d%%" % int(100 * frac))

        # 按像素桶取峰值，既保留尖峰又避免 12 小时两万点卡顿。
        width_px = max(1, int(plot.width()))
        private_buckets: dict[int, tuple[float, float]] = {}
        ws_buckets: dict[int, tuple[float, float]] = {}
        cpu_buckets: dict[int, tuple[float, float]] = {}
        for ts, row in running:
            sw = row.get("sw") or {}
            x = int((ts - start) / span * (width_px - 1))
            if x < 0 or x >= width_px:
                continue
            priv, ws = _mem_pair(sw)
            if x not in private_buckets or priv > private_buckets[x][0]:
                private_buckets[x] = (priv, ts)
            if x not in ws_buckets or ws > ws_buckets[x][0]:
                ws_buckets[x] = (ws, ts)
            cpu = sw.get("cpuPct")
            if isinstance(cpu, (int, float)):
                cpu = float(cpu)
                if x not in cpu_buckets or cpu > cpu_buckets[x][0]:
                    cpu_buckets[x] = (cpu, ts)

        def draw_series(buckets, color, to_y, limit_gap_sec=150.0,
                        style=Qt.SolidLine, width=2):
            painter.setPen(QPen(QColor(color), width, style))
            keys = sorted(buckets)
            prev = None
            for key in keys:
                val, ts = buckets[key]
                x = plot.left() + (width_px - 1 and key / float(width_px - 1)) * plot.width()
                y = to_y(val)
                point = QPointF(x, y)
                if prev is not None and (ts - prev[1]) <= limit_gap_sec:
                    painter.drawLine(prev[2], point)
                prev = (key, ts, point)

        mem_to_y = lambda val: plot.bottom() - plot.height() * min(1.0, val / max_mem)
        # 工作集作为辅助浅色虚线放在底层，避免修剪后的骤降盖过真实的私有内存峰值。
        draw_series(ws_buckets, c["muted"], mem_to_y, style=Qt.DashLine, width=1)
        draw_series(private_buckets, c["accent2"], mem_to_y)
        draw_series(cpu_buckets, c["accent"],
                    lambda val: plot.bottom() - plot.height() * min(1.0, val / 100.0))

        # 图例。
        lx = plot.left() + 6
        ly = plot.top() + 14
        painter.setPen(QPen(QColor(c["accent2"]), 3))
        painter.drawLine(QPointF(lx, ly - 4), QPointF(lx + 18, ly - 4))
        painter.setPen(QPen(QColor(c["text"]), 1))
        painter.drawText(QPointF(lx + 24, ly), "私有内存")
        painter.setPen(QPen(QColor(c["muted"]), 1, Qt.DashLine))
        painter.drawLine(QPointF(lx + 96, ly - 4), QPointF(lx + 114, ly - 4))
        painter.setPen(QPen(QColor(c["text"]), 1))
        painter.drawText(QPointF(lx + 120, ly), "工作集")
        painter.setPen(QPen(QColor(c["accent"]), 3))
        painter.drawLine(QPointF(lx + 192, ly - 4), QPointF(lx + 210, ly - 4))
        painter.setPen(QPen(QColor(c["text"]), 1))
        painter.drawText(QPointF(lx + 216, ly), "SW CPU")


class ForgeDockWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ForgeDock · 锻坞")
        app_icon = _load_app_icon()
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)
        self.resize(1240, 820)
        self.setMinimumSize(1080, 720)
        self.client = backend.BridgeClient()
        self.pool = QThreadPool.globalInstance()
        self._workers = set()
        self._action_pool = QThreadPool(self)
        self._action_pool.setMaxThreadCount(1)
        self._action_workers = set()
        self._actions_rebuild_token = 0
        self._polling = False
        self._really_quit = False
        self._tray_hint_shown = False
        self._last_bug_info = None
        self._selected_bug = None
        self._selected_failure = None
        self._ops_cache = []
        self._settings_cache = backend.settings()
        self._monitor = log_monitor.LogMonitor(self._settings_cache.get("logs"))
        self._monitor_ready = False
        self._monitor_polling = False
        self._monitor_poll_failures = 0
        self._log_events: list[dict] = []
        self._selected_log_event = None
        self._checked_log_seqs: set = set()
        self._read_log_keys: dict = {}
        self._cleared_log_keys: dict = {}
        self._load_log_state()
        self._last_alert_event = None
        self._unread_alerts = 0
        self._last_monitor_result = {}
        self._log_ui_dirty = True
        self._overview_ui_dirty = True
        self._action_ui_dirty = True
        self._actions_rebuilding = False
        self._actions_rebuild_pending = False
        # 动作视图 + 特征树
        self._action_rows: list[dict] = []
        self._action_visible: list[dict] = []
        self._selected_action = None
        self._selected_feature = None
        self._feature_tree_data: dict = {}
        self._feature_tree_loading = False
        self._feature_tree_last_ok = 0.0
        self._ft_retry_not_before = 0.0
        self._ft_retry_delay = 0.0
        self._ft_item_by_key: dict = {}
        self._ft_keys_by_name: dict = {}
        self._ft_expanded_keys: set = set()
        self._action_view_syncing = False
        self._last_agent_snapshot = {}
        self._agent_busy = False
        self._agent_view_sig = None
        self._bridge_online = False
        self._bridge_starting = False
        self._bridge_op_count = None
        self._sw_running = False
        self._repo_downloading = False
        self._update_status_override = ""
        self._latest_release_url = backend.RELEASES_URL
        self._dev_mode = False
        self._github_client_id_saved = ""
        self._download_path = ""
        self._github_session = {}
        self._github_login_dialog = None
        self._github_busy = False
        self._load_ui_state()
        self._github_session = github_auth.load_session(self._github_session_path())
        self._dev_local = None
        self._dev_remote = None
        self._dev_compare = None
        self._dev_scanning_local = False
        self._dev_scanning_remote = False
        self._dev_last_sig = None
        self._dev_pending_at = None
        self._tree_scanning = False
        self._tree_sig_scanning = False
        self._tree_last_sig = None
        self._tree_pending_at = None
        self._tree_scan_sig = None
        self._dev_sig_scanning = False
        self._usage_logs_dir = str(self._settings_cache.get("logs") or "")
        self._sysmon_tab = None
        self._sysmon_chart = None
        self._sysmon_summary_label = None
        self._sysmon_status_label = None
        self._sysmon_loaded = False
        self._sysmon = sysmonitor.SystemMonitor(
            Path(self._usage_logs_dir or str(self._ui_state_path().parent / "logs")) / sysmonitor.STORAGE_FILENAME,
            window_hours=sysmonitor.WINDOW_HOURS,
            interval_sec=sysmonitor.DEFAULT_INTERVAL_SEC,
        )
        self._usage_counter = usagestats.UsageCounter(
            self._usage_logs_dir,
            self._ui_state_path().with_name("forge-dock-usage.json"),
        )
        self._usage_snapshot = self._usage_counter.snapshot()
        self._usage_polling = False
        self._usage_poll_gen = 0
        self._dock_life = docklife.DockLife(
            self._ui_state_path().with_name(docklife.ALIVE_FILENAME),
            Path(self._usage_logs_dir or str(self._ui_state_path().parent / "logs")) / docklife.LIFE_LOG_FILENAME,
            version="%s / SWF %s" % (
                backend.LAUNCHER_VERSION,
                self._settings_cache.get("repoVersion") or backend.app_version(),
            ),
        )
        self._build_ui()
        self._build_tray()
        self._dock_life.start()
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.refresh_all)
        self._timer.start()
        self._bridge_activity_state = "offline"
        self._bridge_activity_color = theme.COLORS["muted"]
        self._bridge_activity_polling = False
        self._bridge_breath_phase = 0.0
        self._bridge_breath_timer = QTimer(self)
        self._bridge_breath_timer.setInterval(70)
        self._bridge_breath_timer.timeout.connect(self._tick_bridge_breath)
        self._bridge_activity_timer = QTimer(self)
        self._bridge_activity_timer.setInterval(1200)
        self._bridge_activity_timer.timeout.connect(self._poll_bridge_activity)
        self._bridge_activity_timer.start()
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(1000)
        self._monitor_timer.timeout.connect(self.poll_monitor)
        self._monitor_timer.start()
        self._sysmon_timer = QTimer(self)
        self._sysmon_timer.setInterval(int(sysmonitor.DEFAULT_INTERVAL_SEC * 1000))
        self._sysmon_timer.timeout.connect(self._tick_sysmon)
        self._ft_refresh_timer = QTimer(self)
        self._ft_refresh_timer.setSingleShot(True)
        self._ft_refresh_timer.timeout.connect(self.refresh_feature_tree)
        self._dev_timer = QTimer(self)
        self._dev_timer.setInterval(2000)
        self._dev_timer.timeout.connect(self._poll_dev_changes)
        self._dev_remote_timer = QTimer(self)
        self._dev_remote_timer.setInterval(15000)
        self._dev_remote_timer.timeout.connect(self._poll_dev_remote)
        self._usage_timer = QTimer(self)
        self._usage_timer.setInterval(1500)
        self._usage_timer.timeout.connect(self._poll_usage_stats)
        self._tree_timer = QTimer(self)
        self._tree_timer.setInterval(2000)
        self._tree_timer.timeout.connect(self._poll_tree_changes)
        self._life_timer = QTimer(self)
        self._life_timer.setInterval(5000)
        self._life_timer.timeout.connect(self._tick_dock_life)
        self._life_timer.start()
        self._log_ui_timer = QTimer(self)
        self._log_ui_timer.setSingleShot(True)
        self._log_ui_timer.timeout.connect(self._flush_log_ui)
        self._action_rebuild_timer = QTimer(self)
        self._action_rebuild_timer.setSingleShot(True)
        self._action_rebuild_timer.timeout.connect(self._flush_action_rebuild)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_dock_about_to_quit)
        self._apply_dev_mode_visibility()
        self._refresh_settings_view(self._settings_cache)
        self._refresh_start_state()
        self._render_github_auth_card()
        self.refresh_bug_history()
        QTimer.singleShot(120, self.refresh_all)
        QTimer.singleShot(80, self.poll_monitor)
        if self._dev_mode:
            QTimer.singleShot(180, self._start_dev_scans)
        self.statusBar().showMessage("ForgeDock 已启动")

    # ---------------------------------------------------------------- UI
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_topbar())

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(24, 16, 24, 12)
        rv.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.page_title = QLabel(PAGE_META[0][0])
        self.page_title.setObjectName("pageTitle")
        self.page_sub = QLabel(PAGE_META[0][1])
        self.page_sub.setObjectName("pageSub")
        title_box.addWidget(self.page_title)
        title_box.addWidget(self.page_sub)
        header.addLayout(title_box)
        self.tree_head_card = QFrame()
        self.tree_head_card.setObjectName("treeHeadCard")
        self.tree_head_card.setStyleSheet(
            "QFrame#treeHeadCard { background:#13233F; border:1px solid #31507C; border-radius:14px; }"
            "QLabel#treeHeadDot { color:#FF7A1A; font-size:14px; font-weight:800; }"
            "QLabel#treeHeadTitle { color:#FFFFFF; font-size:15px; font-weight:800; }"
            "QLabel#treeHeadSub { color:#C5D4EA; font-size:10px; }"
        )
        thc = QHBoxLayout(self.tree_head_card)
        thc.setContentsMargins(14, 7, 16, 7)
        thc.setSpacing(10)
        th_dot = QLabel("●")
        th_dot.setObjectName("treeHeadDot")
        thc.addWidget(th_dot)
        th_text = QVBoxLayout()
        th_text.setSpacing(1)
        self.tree_head_title = QLabel("SW Forge 架构分层")
        self.tree_head_title.setObjectName("treeHeadTitle")
        self.tree_head_sub = QLabel("")
        self.tree_head_sub.setObjectName("treeHeadSub")
        th_text.addWidget(self.tree_head_title)
        th_text.addWidget(self.tree_head_sub)
        thc.addLayout(th_text)
        self.tree_head_card.setVisible(False)
        header.addWidget(self.tree_head_card, 0, Qt.AlignVCenter)
        header.addStretch(1)
        self.refresh_btn = _button("刷新状态", ghost=True, tip="重新读取桥、SolidWorks、日志与 Bug 报告；开发者模式下同时刷新云端仓库")
        self.refresh_btn.clicked.connect(self.on_manual_refresh)
        header.addWidget(self.refresh_btn)
        rv.addLayout(header)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_overview_page())
        self.stack.addWidget(self._build_bug_page())
        self.stack.addWidget(self._build_logs_page())
        self.stack.addWidget(self._build_agents_page())
        self.stack.addWidget(self._build_tree_page())
        self.stack.addWidget(self._build_settings_page())
        self.stack.addWidget(self._build_dev_page())
        rv.addWidget(self.stack, 1)
        outer.addWidget(right, 1)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.poll_label = QLabel("尚未刷新")
        self.poll_label.setObjectName("muted")
        self.status_bar.addPermanentWidget(self.poll_label)

    def _build_topbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topbar")
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(16, 10, 16, 8)
        layout.setSpacing(7)

        top = QHBoxLayout()
        top.setSpacing(10)
        brand = QHBoxLayout()
        brand.setSpacing(8)
        logo = QLabel()
        pix = QPixmap(str(PNG_PATH)) if PNG_PATH.is_file() else QPixmap()
        if not pix.isNull():
            logo.setPixmap(pix.scaled(28, 28, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        brand.addWidget(logo)
        text_box = QVBoxLayout()
        text_box.setSpacing(0)
        t = QLabel("ForgeDock")
        t.setObjectName("brandTitle")
        s = QLabel("锻坞 · SW Forge 辅助坞")
        s.setObjectName("brandSub")
        text_box.addWidget(t)
        text_box.addWidget(s)
        brand.addLayout(text_box)
        top.addLayout(brand)
        top.addSpacing(8)
        self.side_dot = QLabel("●")
        self.side_dot.setStyleSheet("color: #8EA3C2; font-size: 11px;")
        top.addWidget(self.side_dot)
        self.side_bridge = QLabel("桥：检测中")
        self.side_bridge.setStyleSheet("font-size: 12px; font-weight: 600;")
        top.addWidget(self.side_bridge)
        self.side_bridge_btn = _button("一键启动本地桥", ghost=True)
        self.side_bridge_btn.setObjectName("ghostSmall")
        self.side_bridge_btn.setFixedHeight(24)
        self.side_bridge_btn.setToolTip("启动独立的 SW Forge 本地 HTTP 桥，不依赖工作站执行命令")
        self.side_bridge_btn.clicked.connect(self.on_start_bridge)
        self.side_bridge_btn.hide()
        top.addWidget(self.side_bridge_btn)
        top.addStretch(1)
        sep = QFrame()
        sep.setObjectName("topbarSep")
        sep.setFixedSize(1, 22)
        top.addWidget(sep)
        self.side_version = QLabel("ForgeDock %s · SW Forge 检测中" % backend.LAUNCHER_VERSION)
        self.side_version.setObjectName("brandSub")
        top.addWidget(self.side_version)
        self.exit_btn = _button("退出", danger=True, tip="完全退出 ForgeDock（不驻留系统托盘）")
        self.exit_btn.setObjectName("exitSmall")
        self.exit_btn.setFixedHeight(24)
        self.exit_btn.clicked.connect(self.quit_app)
        top.addWidget(self.exit_btn)
        layout.addLayout(top)

        nav_row = QHBoxLayout()
        nav_row.setSpacing(4)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []
        for i, (name, _) in enumerate(PAGE_META):
            btn = QPushButton(name)
            btn.setObjectName("nav")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(34)
            btn.clicked.connect(lambda checked=False, idx=i: self.switch_page(idx))
            self.nav_group.addButton(btn, i)
            self.nav_buttons.append(btn)
            nav_row.addWidget(btn)
        self.nav_buttons[0].setChecked(True)
        self.dev_nav_btn = QPushButton("开发者")
        self.dev_nav_btn.setObjectName("nav")
        self.dev_nav_btn.setCheckable(True)
        self.dev_nav_btn.setCursor(Qt.PointingHandCursor)
        self.dev_nav_btn.setMinimumHeight(34)
        self.dev_nav_btn.setToolTip("本地工具扫描、云端对比与未上传标记")
        self.dev_nav_btn.clicked.connect(lambda checked=False: self.switch_page(len(PAGE_META)))
        self.nav_group.addButton(self.dev_nav_btn, len(PAGE_META))
        self.nav_buttons.append(self.dev_nav_btn)
        settings_btn = self.nav_buttons[len(PAGE_META) - 1]
        nav_row.insertWidget(nav_row.indexOf(settings_btn), self.dev_nav_btn)
        self.dev_nav_btn.hide()
        self.log_nav_btn = self.nav_buttons[2]
        nav_row.addStretch(1)
        layout.addLayout(nav_row)
        return bar

    def _build_overview_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("card")
        hero.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(16, 14, 16, 14)
        hv.setSpacing(6)
        hhead = QHBoxLayout()
        hhead.addWidget(_section_title("开始使用 Forge Dock"))
        hhead.addStretch(1)
        self.start_pill = QLabel("检查中")
        self.start_pill.setObjectName("pill")
        hhead.addWidget(self.start_pill)
        hv.addLayout(hhead)
        self.start_title = QLabel("正在检查环境…")
        self.start_title.setStyleSheet("font-size: 20px; font-weight: 800; color: #FFFFFF;")
        self.start_title.setWordWrap(True)
        hv.addWidget(self.start_title)
        self.start_desc = _muted("正在读取仓库、Agent、桥与 SolidWorks 状态…")
        hv.addWidget(self.start_desc)
        layout.addWidget(hero)

        deploy_card = QFrame()
        deploy_card.setObjectName("card")
        deploy_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        dv = QVBoxLayout(deploy_card)
        dv.setContentsMargins(16, 14, 16, 14)
        dv.setSpacing(8)
        dhead = QHBoxLayout()
        dhead.addWidget(_section_title("第一步：下载仓库内容"))
        dhead.addStretch(1)
        self.start_deploy_pill = QLabel("待下载")
        self.start_deploy_pill.setObjectName("pill")
        dhead.addWidget(self.start_deploy_pill)
        dv.addLayout(dhead)
        self.download_path_label = QLabel("—")
        self.download_path_label.setObjectName("mono")
        self.download_path_label.setWordWrap(True)
        self.download_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        dv.addWidget(self.download_path_label)
        self.download_status_label = _muted("尚未下载仓库内容。")
        dv.addWidget(self.download_status_label)
        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(0)
        self.download_progress.setTextVisible(True)
        self.download_progress.setFormat("%p%")
        self.download_progress.setFixedHeight(18)
        self.download_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #2D4162; border-radius: 5px; background: #0D1728; "
            "color: #E6EDF7; font-size: 11px; text-align: center; }"
            "QProgressBar::chunk { background: #FF7A1A; border-radius: 4px; }")
        self.download_progress.setVisible(False)
        dv.addWidget(self.download_progress)
        drow = QHBoxLayout()
        self.download_repo_btn = _button("下载仓库内容", primary=True)
        self.download_repo_btn.clicked.connect(self.on_download_repo)
        self.download_path_btn = _button("设置下载路径", ghost=True)
        self.download_path_btn.clicked.connect(self.on_set_download_path)
        self.open_download_btn = _button("打开下载目录", ghost=True)
        self.open_download_btn.clicked.connect(self.on_open_download_dir)
        drow.addWidget(self.download_repo_btn)
        drow.addWidget(self.download_path_btn)
        drow.addWidget(self.open_download_btn)
        drow.addStretch(1)
        dv.addLayout(drow)
        dv.addWidget(_muted(
            "下载 %s 的 main 分支源码，默认保存到 Dock 目录的「%s」下。"
            % (backend.GITHUB_REPO, backend.DEFAULT_DOWNLOAD_DIRNAME)))
        layout.addWidget(deploy_card)

        stats = QGridLayout()
        stats.setHorizontalSpacing(12)
        stats.setVerticalSpacing(12)
        self.card_repo = StatCard("仓库内容", theme.COLORS["accent2"])
        self.card_agent = StatCard("Agent 接入", theme.COLORS["purple"])
        self.card_bridge = StatCard("本地桥", theme.COLORS["accent"])
        self.card_sw = StatCard("SolidWorks", theme.COLORS["ok"])
        for i, card in enumerate((self.card_repo, self.card_agent, self.card_bridge, self.card_sw)):
            stats.addWidget(card, 0, i)
            stats.setColumnStretch(i, 1)
        layout.addLayout(stats)

        bridge_row = QHBoxLayout()
        bridge_row.setSpacing(10)
        self.bridge_action_hint = _muted("本地桥未运行，可在 Dock 内一键启动。")
        self.bridge_action_hint.hide()
        bridge_row.addWidget(self.bridge_action_hint, 1)
        self.start_bridge_btn = _button("一键启动本地桥", primary=True)
        self.start_bridge_btn.setToolTip("在 Dock 内启动本地桥（sw.ps1 -Up），无需打开工作站")
        self.start_bridge_btn.clicked.connect(self.on_start_bridge)
        self.start_bridge_btn.hide()
        bridge_row.addWidget(self.start_bridge_btn)
        layout.addLayout(bridge_row)

        self.start_lower = QWidget()
        lower = QHBoxLayout(self.start_lower)
        lower.setContentsMargins(0, 0, 0, 0)
        lower.setSpacing(12)
        fail_card = QFrame()
        fail_card.setObjectName("card")
        fv = QVBoxLayout(fail_card)
        fv.setContentsMargins(16, 12, 16, 12)
        fv.setSpacing(8)
        fh = QHBoxLayout()
        fh.addWidget(_section_title("最近失败 op"))
        fh.addStretch(1)
        fhint = _muted("最近 5 个 run")
        fh.addWidget(fhint)
        fv.addLayout(fh)
        self.recent_fail_table = QTableWidget(0, 4)
        self.recent_fail_table.setHorizontalHeaderLabels(["时间", "op", "错误码", "信息"])
        self.recent_fail_table.verticalHeader().setVisible(False)
        self.recent_fail_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.recent_fail_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.recent_fail_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.recent_fail_table.setAlternatingRowColors(True)
        recent_header = self.recent_fail_table.horizontalHeader()
        for col, width in ((0, 140), (1, 150), (2, 100)):
            recent_header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.recent_fail_table.setColumnWidth(col, width)
        recent_header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.recent_fail_table.setMinimumHeight(220)
        self.recent_fail_table.itemSelectionChanged.connect(self.on_failure_selected)
        self.recent_fail_table.cellDoubleClicked.connect(lambda *_: self.on_use_failure())
        fv.addWidget(self.recent_fail_table, 1)
        fb = QHBoxLayout()
        self.use_failure_btn = _button("用选中项生成 Bug 报告", primary=True)
        self.use_failure_btn.setEnabled(False)
        self.use_failure_btn.clicked.connect(self.on_use_failure)
        fb.addStretch(1)
        fb.addWidget(self.use_failure_btn)
        fv.addLayout(fb)
        lower.addWidget(fail_card, 3)

        log_card = QFrame()
        log_card.setObjectName("card")
        lv = QVBoxLayout(log_card)
        lv.setContentsMargins(16, 12, 16, 12)
        lv.setSpacing(8)
        lh = QHBoxLayout()
        lh.addWidget(_section_title("实时日志（SW + Agent）"))
        lh.addStretch(1)
        self.overview_log_summary = _muted("等待监控…")
        lh.addWidget(self.overview_log_summary)
        log_open_btn = _button("查看日志", ghost=True)
        log_open_btn.clicked.connect(lambda: self.switch_page(2))
        lh.addWidget(log_open_btn)
        lv.addLayout(lh)
        self.overview_log = QPlainTextEdit()
        self.overview_log.setObjectName("logView")
        self.overview_log.setReadOnly(True)
        self.overview_log.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.overview_log.setMaximumBlockCount(300)
        self.overview_log.setMinimumHeight(220)
        self.overview_log.setPlainText("等待日志监控…")
        lv.addWidget(self.overview_log, 1)
        lower.addWidget(log_card, 2)
        self.start_lower.setVisible(False)
        layout.addWidget(self.start_lower, 0)
        self._start_layout = layout
        self._start_lower_index = layout.indexOf(self.start_lower)
        layout.addStretch(1)
        self._start_bottom_stretch_index = layout.count() - 1
        return page

    def _build_console_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(_muted(
            "从 contract.json 读取全部 op；写操作仍要求 doc，并走原有 plan / 开工卡 / 身份绑定守卫。"
            "长任务会转后台 job 自动轮询。"))

        row = QHBoxLayout()
        row.setSpacing(12)
        left = QFrame()
        left.setObjectName("card")
        left.setFixedWidth(330)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(14, 12, 14, 12)
        lv.setSpacing(8)
        lv.addWidget(_section_title("op 列表"))
        self.op_search = QLineEdit()
        self.op_search.setPlaceholderText("搜索 op 名 / 说明…")
        self.op_search.textChanged.connect(self.filter_ops)
        lv.addWidget(self.op_search)
        self.op_list = QListWidget()
        self.op_list.currentItemChanged.connect(self.on_op_selected)
        lv.addWidget(self.op_list, 1)
        self.op_count_label = _muted("")
        lv.addWidget(self.op_count_label)
        row.addWidget(left)

        right = QFrame()
        right.setObjectName("card")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(16, 12, 16, 14)
        rv.setSpacing(9)
        self.op_title = QLabel("选择一个 op")
        self.op_title.setStyleSheet("font-size: 17px; font-weight: 800; color: #FFFFFF;")
        rv.addWidget(self.op_title)
        self.op_desc = _muted("在左侧搜索并选择 op，右侧填 JSON 参数后执行。")
        self.op_desc.setMinimumHeight(36)
        rv.addWidget(self.op_desc)
        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        preset_lbl = QLabel("常用模板")
        preset_lbl.setObjectName("muted")
        preset_row.addWidget(preset_lbl)
        self.preset_combo = QComboBox()
        for label, _, _ in PRESETS:
            self.preset_combo.addItem(label)
        preset_row.addWidget(self.preset_combo, 1)
        apply_preset_btn = _button("填入", ghost=True)
        apply_preset_btn.clicked.connect(self.apply_preset)
        preset_row.addWidget(apply_preset_btn)
        rv.addLayout(preset_row)
        args_lbl = QLabel("参数 JSON")
        args_lbl.setObjectName("muted")
        rv.addWidget(args_lbl)
        self.console_args = QPlainTextEdit()
        self.console_args.setPlainText("{}")
        self.console_args.setFixedHeight(130)
        self.console_args.setObjectName("consoleOut")
        rv.addWidget(self.console_args)
        act_row = QHBoxLayout()
        self.console_run_btn = _button("执行 op", primary=True)
        self.console_run_btn.clicked.connect(self.on_console_run)
        clear_out_btn = _button("清空输出", ghost=True)
        clear_out_btn.clicked.connect(lambda: self.console_out.clear())
        act_row.addWidget(self.console_run_btn)
        act_row.addWidget(clear_out_btn)
        act_row.addStretch(1)
        rv.addLayout(act_row)
        out_lbl = QLabel("返回")
        out_lbl.setObjectName("muted")
        rv.addWidget(out_lbl)
        self.console_out = QPlainTextEdit()
        self.console_out.setObjectName("consoleOut")
        self.console_out.setReadOnly(True)
        rv.addWidget(self.console_out, 1)
        row.addWidget(right, 1)
        layout.addLayout(row, 1)
        return page

    def _build_bug_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_scroll.setFixedWidth(400)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        form_card = QFrame()
        form_card.setObjectName("card")
        fv = QVBoxLayout(form_card)
        fv.setContentsMargins(16, 14, 16, 14)
        fv.setSpacing(10)
        fv.addWidget(_section_title("上报 Bug"))
        self.bug_intro_label = _muted("只填标题、现象和邮箱即可发送。")
        fv.addWidget(self.bug_intro_label)
        self.bug_alert_banner = QFrame()
        self.bug_alert_banner.setObjectName("alertBanner")
        self.bug_alert_banner.setVisible(False)
        abl = QHBoxLayout(self.bug_alert_banner)
        abl.setContentsMargins(10, 8, 10, 8)
        abl.setSpacing(8)
        self.bug_alert_label = QLabel("● 检测到新的错误告警")
        self.bug_alert_label.setStyleSheet("color: #FF5C6C; font-weight: 700;")
        self.bug_alert_label.setWordWrap(True)
        abl.addWidget(self.bug_alert_label, 1)
        self.bug_alert_prefill_btn = _button("填入此错误", ghost=True)
        self.bug_alert_prefill_btn.clicked.connect(self.on_use_last_alert_bug)
        abl.addWidget(self.bug_alert_prefill_btn)
        fv.addWidget(self.bug_alert_banner)
        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bug_title = QLineEdit()
        self.bug_title.setPlaceholderText("例如：feat_chamfer 倒角失败")
        form.addRow("标题", self.bug_title)
        self.bug_desc = QTextEdit()
        self.bug_desc.setPlaceholderText("发生了什么？…")
        self.bug_desc.setFixedHeight(96)
        form.addRow("现象", self.bug_desc)
        self.bug_email = QLineEdit()
        self.bug_email.setPlaceholderText("必填；收件人可回复你")
        form.addRow("反馈人邮箱", self.bug_email)
        fv.addLayout(form)

        self.bug_adv_toggle = QCheckBox("高级选项（op、错误码、复现步骤等）")
        self.bug_adv_toggle.toggled.connect(self._toggle_bug_advanced)
        fv.addWidget(self.bug_adv_toggle)
        self.bug_adv_panel = QWidget()
        adv = QVBoxLayout(self.bug_adv_panel)
        adv.setContentsMargins(0, 0, 0, 0)
        adv.setSpacing(8)
        aform = QFormLayout()
        aform.setHorizontalSpacing(10)
        aform.setVerticalSpacing(8)
        aform.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bug_severity = QComboBox()
        self.bug_severity.addItems(["normal", "low", "high", "critical"])
        aform.addRow("严重级别", self.bug_severity)
        self.bug_op = QLineEdit()
        self.bug_op.setPlaceholderText("如 feat_edit")
        aform.addRow("组件 / op", self.bug_op)
        self.bug_code = QLineEdit()
        self.bug_code.setPlaceholderText("如 EDIT_NOT_SUPPORTED")
        aform.addRow("错误码", self.bug_code)
        self.bug_msg = QLineEdit()
        self.bug_msg.setPlaceholderText("错误信息")
        aform.addRow("错误信息", self.bug_msg)
        self.bug_steps = QPlainTextEdit()
        self.bug_steps.setPlaceholderText("每行一步…")
        self.bug_steps.setFixedHeight(70)
        aform.addRow("复现步骤", self.bug_steps)
        self.bug_expected = QLineEdit()
        aform.addRow("预期结果", self.bug_expected)
        self.bug_actual = QLineEdit()
        aform.addRow("实际结果", self.bug_actual)
        adv.addLayout(aform)
        opts = QHBoxLayout()
        self.bug_include_logs = QCheckBox("包含脱敏日志")
        self.bug_include_logs.setChecked(True)
        opts.addWidget(self.bug_include_logs)
        opts.addWidget(QLabel("行数"))
        self.bug_log_lines = QSpinBox()
        self.bug_log_lines.setRange(0, 500)
        self.bug_log_lines.setValue(80)
        opts.addWidget(self.bug_log_lines)
        self.bug_include_health = QCheckBox("附带环境探测")
        self.bug_include_health.setChecked(True)
        opts.addWidget(self.bug_include_health)
        opts.addStretch(1)
        adv.addLayout(opts)
        self.bug_adv_panel.setVisible(False)
        fv.addWidget(self.bug_adv_panel)

        fv.addWidget(_muted(
            "经 FlowForm 发给固定收件人；日志已脱敏，仍可能含文档名、特征名。"))
        self.bug_privacy_ack = QCheckBox("我已确认以上内容可以发送")
        self.bug_privacy_ack.toggled.connect(self._update_bug_send_state)
        fv.addWidget(self.bug_privacy_ack)
        bug_btns = QHBoxLayout()
        self.bug_submit_btn = _button("预览", ghost=True)
        self.bug_submit_btn.clicked.connect(self.on_generate_bug)
        self.bug_send_btn = _button("发送报告", primary=True)
        self.bug_send_btn.setEnabled(False)
        self.bug_send_btn.clicked.connect(self.on_send_bug)
        bug_btns.addWidget(self.bug_submit_btn)
        bug_btns.addWidget(self.bug_send_btn, 1)
        fv.addLayout(bug_btns)
        fv.addStretch(1)
        left_scroll.setWidget(form_card)
        layout.addWidget(left_scroll)

        right = QVBoxLayout()
        right.setSpacing(12)
        result_card = QFrame()
        result_card.setObjectName("card")
        rv = QVBoxLayout(result_card)
        rv.setContentsMargins(16, 12, 16, 12)
        rv.setSpacing(8)
        rv.addWidget(_section_title("发送结果"))
        self.bug_result = QPlainTextEdit()
        self.bug_result.setObjectName("logView")
        self.bug_result.setReadOnly(True)
        self.bug_result.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.bug_result.setMinimumHeight(180)
        self.bug_result.setPlaceholderText("还没有报告。填好左侧后点“发送报告”。")
        rv.addWidget(self.bug_result)
        rb = QHBoxLayout()
        self.bug_open_dir_btn = _button("打开报告目录", primary=True)
        self.bug_open_dir_btn.clicked.connect(lambda: self.open_bug_file("dir"))
        self.bug_copy_btn = _button("复制摘要", ghost=True)
        self.bug_copy_btn.clicked.connect(self.copy_bug_summary)
        rb.addWidget(self.bug_open_dir_btn)
        rb.addWidget(self.bug_copy_btn)
        rb.addStretch(1)
        rv.addLayout(rb)
        right.addWidget(result_card)

        hist_card = QFrame()
        hist_card.setObjectName("card")
        hv = QVBoxLayout(hist_card)
        hv.setContentsMargins(16, 12, 16, 12)
        hv.setSpacing(8)
        hh = QHBoxLayout()
        hh.addWidget(_section_title("历史报告"))
        hh.addStretch(1)
        refresh_hist = _button("刷新", ghost=True)
        refresh_hist.clicked.connect(self.refresh_bug_history)
        hh.addWidget(refresh_hist)
        hv.addLayout(hh)
        self.bug_history = QListWidget()
        self.bug_history.itemSelectionChanged.connect(self.on_bug_history_selected)
        self.bug_history.itemDoubleClicked.connect(lambda *_: self.open_bug_file("dir", selected=True))
        hv.addWidget(self.bug_history, 1)
        hv.addWidget(_muted("双击历史报告打开所在目录"))
        right.addWidget(hist_card, 1)
        layout.addLayout(right, 1)
        return page

    def _build_raw_logs_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        layout.addWidget(_muted(
            "只读监控 SW 桥、SolidWorks、Agent MCP 与 Dock 事件；仅新增错误/警告触发托盘告警，"
            "已拦截不告警，不改原日志、不自动重启桥。"))

        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.log_source = QComboBox()
        self.log_source.addItem("全部来源", "all")
        for key in ("sw_event", "sw_op", "sw_stderr", "sw_alert", "agent", "dock", "monitor"):
            self.log_source.addItem(log_monitor.SOURCE_LABELS[key], key)
        self.log_source.currentIndexChanged.connect(self._render_log_table)
        controls.addWidget(self.log_source)

        self.log_level = QComboBox()
        self.log_level.addItem("全部级别", "all")
        self.log_level.addItem("错误", "error")
        self.log_level.addItem("已拦截", "guard")
        self.log_level.addItem("警告", "warn")
        self.log_level.addItem("信息", "info")
        self.log_level.currentIndexChanged.connect(self._render_log_table)
        controls.addWidget(self.log_level)

        self.log_only_abnormal = QCheckBox("只看异常")
        self.log_only_abnormal.setChecked(True)
        self.log_only_abnormal.setToolTip("默认只显示错误、已拦截、警告；取消勾选可查看正常桥事件与 op 明细")
        self.log_only_abnormal.toggled.connect(self._render_log_table)
        controls.addWidget(self.log_only_abnormal)

        self.log_follow = QCheckBox("跟随最新")
        self.log_follow.setChecked(True)
        self.log_follow.toggled.connect(lambda checked: self._render_log_table() if checked else None)
        controls.addWidget(self.log_follow)

        self.log_multi = QCheckBox("多选")
        self.log_multi.setToolTip("显示复选框，可勾选多条异常合并生成一份 Bug 报告")
        self.log_multi.toggled.connect(self.on_log_multi_toggled)
        controls.addWidget(self.log_multi)

        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("搜索 op / 错误码 / 内容…")
        self.log_search.setClearButtonEnabled(True)
        self.log_search.setMinimumHeight(34)
        self.log_search.textChanged.connect(self._render_log_table)
        controls.addWidget(self.log_search, 1)

        clear_btn = _button("清空视图", ghost=True)
        clear_btn.clicked.connect(self.on_clear_log_view)
        controls.addWidget(clear_btn)
        open_dir_btn = _button("打开日志目录", ghost=True)
        open_dir_btn.clicked.connect(lambda: self._open_path(self._settings_cache.get("logs", "")))
        controls.addWidget(open_dir_btn)
        layout.addLayout(controls)

        self.log_model = LogTableModel(self, key_fn=self._log_event_key)
        self.log_model.checkedChanged.connect(self._update_log_bug_button)
        self.log_table = QTableView()
        self.log_table.setModel(self.log_model)
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.log_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.log_table.setAlternatingRowColors(True)
        self.log_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        log_header = self.log_table.horizontalHeader()
        log_header.setSectionResizeMode(0, QHeaderView.Fixed)
        self.log_table.setColumnWidth(0, 36)
        for col, width in ((1, 140), (2, 64), (3, 84)):
            log_header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.log_table.setColumnWidth(col, width)
        log_header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.log_table.setColumnHidden(0, True)
        self.log_table.selectionModel().selectionChanged.connect(self.on_log_selected)
        layout.addWidget(self.log_table, 1)

        detail_card = QFrame()
        detail_card.setObjectName("card")
        dv = QVBoxLayout(detail_card)
        dv.setContentsMargins(14, 10, 14, 12)
        dv.setSpacing(8)
        self.log_detail = QPlainTextEdit()
        self.log_detail.setObjectName("consoleOut")
        self.log_detail.setReadOnly(True)
        self.log_detail.setPlaceholderText("选中一条日志查看详情；多选后可勾选多条合并发送")
        self.log_detail.setFixedHeight(116)
        dv.addWidget(self.log_detail)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.log_bug_btn = _button("用选中日志生成 Bug 报告", primary=True)
        self.log_bug_btn.setEnabled(False)
        self.log_bug_btn.clicked.connect(self.on_log_use_bug)
        actions.addWidget(self.log_bug_btn)
        self.log_checked_label = _muted("")
        self.log_checked_label.setVisible(False)
        actions.addWidget(self.log_checked_label)

        self.log_read_all_btn = _button("全部已读", ghost=True)
        self.log_read_all_btn.setToolTip("将当前筛选结果全部标记为已读")
        self.log_read_all_btn.setEnabled(False)
        self.log_read_all_btn.clicked.connect(self.on_mark_all_logs_read)
        actions.addWidget(self.log_read_all_btn)

        self.log_clear_read_btn = _button("清除已读", ghost=True)
        self.log_clear_read_btn.setToolTip("从当前视图中移除已读日志；之后重启 ForgeDock 也不会再显示这些日志")
        self.log_clear_read_btn.setEnabled(False)
        self.log_clear_read_btn.clicked.connect(self.on_clear_read_logs)
        actions.addWidget(self.log_clear_read_btn)

        copy_btn = _button("复制当前筛选结果", ghost=True)
        copy_btn.clicked.connect(self.on_copy_log_filtered)
        actions.addWidget(copy_btn)
        actions.addStretch(1)
        dv.addLayout(actions)
        layout.addWidget(detail_card)
        return page

    def _build_logs_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        overview = QFrame()
        overview.setObjectName("overviewBar")
        ov = QHBoxLayout(overview)
        ov.setContentsMargins(14, 9, 14, 9)
        ov.setSpacing(14)
        ov.addWidget(_section_title("实时概览"))
        self.log_summary = _muted("等待监控…")
        self.log_summary.setMinimumHeight(20)
        ov.addWidget(self.log_summary, 1)
        layout.addWidget(overview)

        self.log_tabs = QTabWidget()
        self.action_tab = self._build_actions_tab()
        self.raw_log_tab = self._build_raw_logs_tab()
        self.log_tabs.addTab(self.action_tab, "AI 动作")
        self.log_tabs.addTab(self.raw_log_tab, "原始日志")
        self.log_tabs.currentChanged.connect(self._on_log_tab_changed)
        layout.addWidget(self.log_tabs, 1)
        return page

    def _build_actions_tab(self) -> QWidget:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(16, 14, 16, 16)
        outer.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.action_count = QLabel("等待动作…")
        self.action_count.setObjectName("actionCount")
        bar.addWidget(self.action_count)
        bar.addStretch(1)

        self.action_only_problems = QCheckBox("只看错误/告警")
        self.action_only_problems.setObjectName("errorFilterCheck")
        self.action_only_problems.setToolTip(
            "只显示失败、已拦截、回滚/警告，以及伴随 SolidWorks 提示音/弹窗告警的动作")
        self.action_only_problems.toggled.connect(self._render_action_stream)
        bar.addWidget(self.action_only_problems)

        self.action_hide_readonly = QCheckBox("隐藏只读动作")
        self.action_hide_readonly.setToolTip("隐藏检查模型、查看状态等不修改模型的只读动作")
        self.action_hide_readonly.toggled.connect(self._render_action_stream)
        bar.addWidget(self.action_hide_readonly)

        self.action_follow = QCheckBox("跟随最新")
        self.action_follow.setChecked(True)
        self.action_follow.toggled.connect(
            lambda checked: self._scroll_action_to_latest() if checked else None)
        bar.addWidget(self.action_follow)

        self.action_search = QLineEdit()
        self.action_search.setPlaceholderText("搜索工具 / 动作 / 特征 / 零件…")
        self.action_search.setClearButtonEnabled(True)
        self.action_search.setMinimumWidth(200)
        self.action_search.setMinimumHeight(34)
        self.action_search.textChanged.connect(self._render_action_stream)
        bar.addWidget(self.action_search, 1)
        outer.addLayout(bar)

        info_bar = QHBoxLayout()
        info_bar.setSpacing(10)
        self.action_problem_summary = QLabel("")
        self.action_problem_summary.setObjectName("problemSummary")
        self.action_problem_summary.setTextFormat(Qt.RichText)
        self.action_problem_summary.setToolTip("当前动作流里的错误与告警数量；勾选上方“只看错误/告警”可只看这些记录")
        info_bar.addWidget(self.action_problem_summary)
        self.action_unmatched_alert = QLabel("")
        self.action_unmatched_alert.setVisible(False)
        self.action_unmatched_alert.setStyleSheet(
            "color: %s; font-weight: 700;" % theme.COLORS["warn"])
        self.action_unmatched_alert.setToolTip(
            "这些 SolidWorks 提示音/弹窗发生时，没有检测到正在执行的 AI 工具动作"
            "（可能是手动操作或非桥接工具触发）；它们只保留在原始日志里，不作为动作步骤显示。")
        info_bar.addWidget(self.action_unmatched_alert)
        info_bar.addStretch(1)
        self.action_link_hint = _muted("点右侧动作可在左侧定位特征，反之亦然。")
        self.action_link_hint.setContentsMargins(2, 0, 2, 0)
        info_bar.addWidget(self.action_link_hint)
        outer.addLayout(info_bar)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)

        left = QFrame()
        left.setObjectName("card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(16, 14, 16, 14)
        lv.setSpacing(8)
        lv.addWidget(_muted("当前零件"))
        self.ft_title = QLabel("未打开零件")
        self.ft_title.setStyleSheet("font-size: 18px; font-weight: 800; color: #FFFFFF;")
        self.ft_title.setWordWrap(True)
        self.ft_title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.ft_title.setToolTip("当前 SolidWorks 正在编辑的零件名称")
        lv.addWidget(self.ft_title)
        self.ft_sub = _muted("等待读取特征树…")
        lv.addWidget(self.ft_sub)

        sep = QFrame()
        sep.setObjectName("hline")
        sep.setFixedHeight(1)
        lv.addWidget(sep)

        ft_head = QHBoxLayout()
        ft_head.setSpacing(6)
        ft_head.addWidget(_section_title("特征树"))
        ft_head.addStretch(1)
        self.ft_expand_btn = _button("展开", ghost=True)
        self.ft_expand_btn.setToolTip("展开全部特征及其下的草图")
        self.ft_expand_btn.clicked.connect(self.expand_all_features)
        ft_head.addWidget(self.ft_expand_btn)
        self.ft_collapse_btn = _button("折叠", ghost=True)
        self.ft_collapse_btn.setToolTip("折叠所有子节点，只保留顶层特征；点特征前的箭头可单独展开")
        self.ft_collapse_btn.clicked.connect(self.collapse_all_features)
        ft_head.addWidget(self.ft_collapse_btn)
        self.ft_refresh_btn = _button("刷新", ghost=True)
        self.ft_refresh_btn.setToolTip("重新从 SolidWorks 读取当前文档的真实特征树")
        self.ft_refresh_btn.clicked.connect(lambda: self.refresh_feature_tree(manual=True))
        ft_head.addWidget(self.ft_refresh_btn)
        lv.addLayout(ft_head)

        self.ft_tree = QTreeWidget()
        self.ft_tree.setHeaderHidden(True)
        self.ft_tree.setColumnCount(1)
        self.ft_tree.setIndentation(18)
        self.ft_tree.setRootIsDecorated(True)
        self.ft_tree.setItemsExpandable(True)
        self.ft_tree.setUniformRowHeights(True)
        self.ft_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.ft_tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.ft_tree.itemSelectionChanged.connect(self.on_feature_tree_selected)
        self.ft_tree.itemExpanded.connect(self._on_feature_tree_expanded)
        self.ft_tree.itemCollapsed.connect(self._on_feature_tree_collapsed)
        lv.addWidget(self.ft_tree, 1)
        left.setMinimumWidth(250)
        splitter.addWidget(left)

        right_split = QSplitter(Qt.Vertical)
        right_split.setChildrenCollapsible(False)
        right_split.setHandleWidth(12)

        self.action_model = ActionListModel(self._format_action_item, self)
        self.action_list = QListView()
        self.action_list.setObjectName("actionList")
        self.action_list.setModel(self.action_model)
        self.action_list.setItemDelegate(ActionItemDelegate(self.action_list))
        self.action_list.setWordWrap(True)
        self.action_list.setTextElideMode(Qt.ElideNone)
        self.action_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.action_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.action_list.setSpacing(2)
        self.action_list.setMinimumHeight(160)
        self.action_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.action_list.selectionModel().currentChanged.connect(self.on_action_item_changed)
        right_split.addWidget(self.action_list)

        detail_card = QFrame()
        detail_card.setObjectName("card")
        detail_card.setMinimumHeight(104)
        dv = QVBoxLayout(detail_card)
        dv.setContentsMargins(14, 10, 14, 12)
        dv.setSpacing(8)
        detail_head = QHBoxLayout()
        detail_head.setSpacing(8)
        detail_head.addWidget(_section_title("动作详情"))
        detail_sub = _muted("排障用 · 含原始记录")
        detail_sub.setWordWrap(False)
        detail_sub.setToolTip("排障时查看完整原始技术记录")
        detail_head.addWidget(detail_sub)
        detail_head.addStretch(1)
        self.action_save_case_btn = _button(
            "存为失败用例", ghost=True,
            tip="把当前失败动作的 op/args/错误码/原始日志保存为回归用例（只归档，不自动执行）")
        self.action_save_case_btn.setEnabled(False)
        self.action_save_case_btn.clicked.connect(self._on_save_action_case)
        detail_head.addWidget(self.action_save_case_btn)
        dv.addLayout(detail_head)
        self.action_detail = QPlainTextEdit()
        self.action_detail.setObjectName("consoleOut")
        self.action_detail.setReadOnly(True)
        self.action_detail.setMinimumHeight(54)
        self.action_detail.setPlaceholderText("选中一条动作查看详情与原始记录")
        dv.addWidget(self.action_detail, 1)
        right_split.addWidget(detail_card)
        right_split.setStretchFactor(0, 1)
        right_split.setStretchFactor(1, 0)
        right_split.setSizes([470, 120])

        splitter.addWidget(right_split)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([335, 665])
        outer.addWidget(splitter, 1)
        return tab

    def _on_log_tab_changed(self, index: int):
        if not hasattr(self, "log_tabs"):
            return
        if self.log_tabs.widget(index) is getattr(self, "action_tab", None):
            self._render_action_stream()
            if not self._feature_tree_data or (time.time() - self._feature_tree_last_ok > 5.0):
                self.refresh_feature_tree()
        elif self._sysmon_tab is not None and self.log_tabs.widget(index) is self._sysmon_tab:
            self._update_sysmon_ui()

    def _current_page(self) -> int:
        return self.stack.currentIndex() if hasattr(self, "stack") else -1

    def _is_log_page(self) -> bool:
        return self._current_page() == 2

    def _is_start_page(self) -> bool:
        return self._current_page() == 0

    def _schedule_log_ui_refresh(self, delay_ms: int = LOG_UI_DEBOUNCE_MS):
        """日志/总览 UI 合并刷新：隐藏页只记脏标记，避免无意义全量重建。"""
        self._log_ui_dirty = True
        self._overview_ui_dirty = True
        if not hasattr(self, "_log_ui_timer"):
            return
        if not self._log_ui_timer.isActive():
            self._log_ui_timer.start(max(0, int(delay_ms)))

    def _flush_log_ui(self):
        if self._is_log_page():
            self._log_ui_dirty = False
            self._render_log_table(force=True)
        if self._is_log_page() or self._is_start_page():
            self._overview_ui_dirty = False
            self._render_overview_logs(force=True)

    def _rebuild_actions(self):
        self._action_ui_dirty = True
        self._schedule_action_rebuild()

    def _schedule_action_rebuild(self, delay_ms: int = ACTION_REBUILD_DEBOUNCE_MS):
        if not self._is_log_page():
            return
        if hasattr(self, "_action_rebuild_timer"):
            if not self._action_rebuild_timer.isActive():
                self._action_rebuild_timer.start(max(0, int(delay_ms)))
        else:
            self._flush_action_rebuild()

    def _flush_action_rebuild(self):
        if not self._is_log_page():
            return
        if self._actions_rebuilding:
            self._actions_rebuild_pending = True
            return
        events = list(self._log_events)
        self._actions_rebuilding = True
        self._actions_rebuild_pending = False
        token = getattr(self, "_actions_rebuild_token", 0) + 1
        self._actions_rebuild_token = token

        def work():
            return action_log.translate_events_with_meta(events)

        def done(result):
            self._actions_rebuilding = False
            if token != self._actions_rebuild_token:
                return
            if not self._is_log_page():
                self._action_ui_dirty = True
                return
            self._action_rows, self._unattributed_alerts = result
            self._action_ui_dirty = False
            self._render_unattributed_alerts()
            self._render_action_stream(force=True)
            if self._actions_rebuild_pending or self._action_ui_dirty:
                self._actions_rebuild_pending = False
                self._schedule_action_rebuild(80)

        def failed(message):
            self._actions_rebuilding = False
            self._action_ui_dirty = True
            self.statusBar().showMessage("动作流刷新失败：%s" % str(message)[:120])

        worker = Worker(work)
        worker.signals.done.connect(done)
        worker.signals.error.connect(failed)
        worker.signals.finished.connect(lambda w=worker: self._action_workers.discard(w))
        self._action_workers.add(worker)
        self._action_pool.start(worker)

    def _current_part_name(self) -> str:
        if not hasattr(self, "ft_title"):
            return ""
        title = self.ft_title.text().strip()
        if not title or title == "未打开零件":
            return ""
        return title

    def _current_part_actions(self) -> list[dict]:
        """右侧动作流只展示当前零件最近一段动作。"""
        if not hasattr(self, "ft_title"):
            return list(self._action_rows)
        part = self._current_part_name()
        if not part:
            return []
        return action_log.filter_actions_for_current_doc(self._action_rows, part)

    def _render_unattributed_alerts(self):
        if not hasattr(self, "action_unmatched_alert"):
            return
        alerts = getattr(self, "_unattributed_alerts", []) or []
        if hasattr(self, "ft_title"):
            current_actions = self._current_part_actions()
            if not current_actions:
                alerts = []
            else:
                times = [str(a.get("time") or "") for a in current_actions
                         if str(a.get("time") or "")]
                if times:
                    cutoff = min(times)
                    alerts = [a for a in alerts
                              if str(a.get("time") or "") >= cutoff]
        if not alerts:
            self.action_unmatched_alert.setVisible(False)
            return
        labels = []
        for alert in alerts:
            label = str(alert.get("label") or "告警")
            if label not in labels:
                labels.append(label)
        kind_text = "/".join(labels[:2]) if labels else "告警"
        self.action_unmatched_alert.setText(
            "告警：%d 次%s未对应到工具动作" % (len(alerts), kind_text))
        tips = ["以下提示音/弹窗发生时未检测到 AI 工具在执行（只保留在原始日志）："]
        for alert in alerts[-8:]:
            short_t = str(alert.get("time") or "")[11:19]
            text = str(alert.get("text") or alert.get("label") or "告警").strip()
            tips.append("  %s  %s" % (short_t, text))
        if len(alerts) > 8:
            tips.append("  …另有 %d 条" % (len(alerts) - 8))
        self.action_unmatched_alert.setToolTip("\n".join(tips))
        self.action_unmatched_alert.setVisible(True)

    @staticmethod
    def _format_action_item(action: dict) -> str:
        """列表行只保留：时间 · 工具 · 特征/动作 · 短状态 · 用时。"""
        t = str(action.get("time") or "")
        short_t = t[11:19] if len(t) >= 19 else t
        tool = str(action.get("tool") or "").strip()
        title = str(action.get("title") or "操作").strip()
        head = tool or title
        if (tool and title and title != tool
                and not title.startswith("执行操作 ")
                and not title.startswith("调用工具 ")):
            head = "%s（%s）" % (tool, title)
        parts: list[str] = [head] if head else []
        refs = action_log.action_feature_names(action)
        if refs:
            shown = refs[:2]
            feat_text = "、".join(shown)
            if len(refs) > len(shown):
                feat_text += " +%d" % (len(refs) - len(shown))
            parts.append(feat_text)
        status_text = _compact_action_status(action)
        if status_text:
            parts.append(status_text)
        duration_text = _format_duration_ms(action.get("durationMs"))
        if duration_text:
            parts.append(duration_text)
        device_text = _format_action_device_brief(action)
        if device_text:
            parts.append(device_text)
        severity = action_log.action_severity(action)
        mark = {"error": "× ", "warn": "! ", "running": "> "}.get(severity, "")
        time_text = (short_t + "  ") if short_t else ""
        return mark + time_text + " · ".join(parts)

    @staticmethod
    def _action_detail_text(action: dict) -> str:
        tool = str(action.get("tool") or "").strip()
        title = str(action.get("title") or "操作").strip()
        head = ("%s · %s" % (tool, title)) if tool and tool != title else title
        lines = ["%s  [%s]" % (head, action.get("statusLabel") or "")]
        if action.get("time"):
            lines.append("时间：" + str(action.get("time")))
        duration_text = _format_duration_ms(action.get("durationMs"))
        if duration_text:
            lines.append("用时：" + duration_text)
        summary = str(action.get("summary") or "").strip()
        if summary:
            lines.append("摘要：" + summary)
        refs = action_log.action_feature_names(action)
        if refs:
            lines.append("涉及特征：" + "、".join(refs))
        if action.get("doc"):
            lines.append("文档：" + str(action.get("doc")))
        if action.get("message"):
            lines.append("说明：" + str(action.get("message")))
        dev_start = action.get("deviceStart") if isinstance(action.get("deviceStart"), dict) else None
        dev_end = action.get("deviceEnd") if isinstance(action.get("deviceEnd"), dict) else None
        if dev_end is None and isinstance(action.get("device"), dict):
            dev_end = action.get("device")
        if dev_start or dev_end:
            lines.append("")
            lines.append("设备状态：")
            if dev_start:
                lines.append("  开始：" + sysmonitor.format_device_line(dev_start))
            if dev_end:
                lines.append("  返回：" + sysmonitor.format_device_line(dev_end))
            elif str(action.get("status") or "") == "running":
                lines.append("  返回：尚未返回")
        alerts = action.get("alerts") or []
        if alerts:
            lines.append("")
            lines.append("伴随告警（发生在本次动作执行期间）：")
            for alert in alerts:
                short_t = str(alert.get("time") or "")[11:19]
                label = str(alert.get("label") or "告警")
                text = str(alert.get("text") or "").strip()
                lines.append("  • %s%s%s" % (
                    (short_t + "  ") if short_t else "",
                    label,
                    ("：" + text) if text else "",
                ))
        lines.append("")
        lines.append("原始记录：")
        try:
            lines.append(json.dumps(action.get("raw") or {}, ensure_ascii=False, indent=2))
        except Exception:  # noqa: BLE001
            lines.append(str(action.get("raw") or ""))
        return "\n".join(lines)

    def _filtered_actions(self) -> list[dict]:
        only_problems = (
            bool(self.action_only_problems.isChecked())
            if hasattr(self, "action_only_problems") else False
        )
        hide_readonly = bool(self.action_hide_readonly.isChecked()) if hasattr(self, "action_hide_readonly") else False
        query = self.action_search.text().strip().lower() if hasattr(self, "action_search") else ""
        out = []
        for action in self._current_part_actions():
            if only_problems and not action_log.action_is_problem(action):
                continue
            if hide_readonly and action.get("readOnly"):
                continue
            if query:
                hay = " ".join([
                    str(action.get("tool") or ""),
                    str(action.get("title") or ""),
                    str(action.get("summary") or ""),
                    str(action.get("doc") or ""),
                    str(action.get("action") or ""),
                    str(action.get("statusLabel") or ""),
                    str(action.get("alertSummary") or ""),
                    _format_action_device_brief(action),
                    " ".join(action_log.action_feature_names(action)),
                ]).lower()
                if query not in hay:
                    continue
            out.append(action)
        return out

    def _update_action_problem_summary(self):
        if not hasattr(self, "action_problem_summary"):
            return
        err = 0
        warn = 0
        for action in self._current_part_actions():
            severity = action_log.action_severity(action)
            if severity == "error":
                err += 1
            elif severity == "warn":
                warn += 1
        global_err = 0
        global_warn = 0
        for action in (self._action_rows or []):
            severity = action_log.action_severity(action)
            if severity == "error":
                global_err += 1
            elif severity == "warn":
                global_warn += 1
        part = self._current_part_name()
        part_tip = ("当前零件：%s\n当前统计只看这个零件的动作；全局统计覆盖全部文档与无文档动作。"
                    % part) if part else "当前未识别到活动零件，当前零件统计为空；全局统计覆盖全部文档与无文档动作。"
        c = theme.COLORS
        global_text = "全局错误 %d · 全局告警 %d" % (global_err, global_warn)
        if not err and not warn:
            if global_err or global_warn:
                self.action_problem_summary.setText(
                    "当前零件无错误/告警 · <span style='color:%s; font-weight:700'>%s</span>"
                    % (c["err"] if global_err else c["warn"], global_text))
                self.action_problem_summary.setToolTip(
                    part_tip + "\n当前零件动作流中没有错误、失败、拦截或伴随提示音/弹窗告警的动作，"
                    "但全局动作流里仍有 %s。" % global_text)
            else:
                self.action_problem_summary.setText(
                    "<span style='color:%s; font-weight:700'>无错误/告警</span>" % c["ok"])
                self.action_problem_summary.setToolTip(
                    part_tip + "\n当前零件与全局动作流中都没有错误、失败、拦截或伴随提示音/弹窗告警的动作")
            return
        parts = []
        if err:
            parts.append(
                "<span style='color:%s; font-weight:800'>错误 %d</span>" % (c["err"], err))
        if warn:
            parts.append(
                "<span style='color:%s; font-weight:800'>告警 %d</span>" % (c["warn"], warn))
        parts.append("<span style='color:%s'>%s</span>" % (c["muted"], global_text))
        self.action_problem_summary.setText(" · ".join(parts))
        self.action_problem_summary.setToolTip(
            part_tip + "\n当前零件错误 %d 条（红色）、告警 %d 条（黄色）；%s。勾选“只看错误/告警”只筛选当前零件动作。"
            % (err, warn, global_text)
        )

    def _render_action_stream(self, *_args, force: bool = False):
        if not hasattr(self, "action_list"):
            return
        if not force and hasattr(self, "stack") and self.stack.currentIndex() != 2:
            self._action_ui_dirty = True
            return
        self._action_ui_dirty = False
        self._update_action_problem_summary()
        current_actions = self._current_part_actions()
        rows = self._filtered_actions()
        shown = rows[-ACTION_VISIBLE_ROWS:]
        self._action_visible = shown
        selected_id = self._selected_action.get("id") if isinstance(self._selected_action, dict) else None
        sm = self.action_list.selectionModel()
        sm.blockSignals(True)
        self.action_model.set_actions(shown)
        target_row = None
        if selected_id:
            for idx, action in enumerate(shown):
                if action.get("id") == selected_id:
                    target_row = idx
                    break
        if target_row is not None:
            index = self.action_model.index(target_row, 0)
            self.action_list.setCurrentIndex(index)
            sm.select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            self.action_list.scrollTo(index)
            fresh = shown[target_row]
            if fresh is not self._selected_action:
                # 增量刷新后动作状态可能已变（running→error），详情/归档按钮要跟着更新。
                self._apply_action_selection(fresh, sync_tree=False)
        elif selected_id:
            # 选中的动作被筛选隐藏了：清掉选中态，避免详情和列表错位
            sm.clearSelection()
            self.action_list.setCurrentIndex(QModelIndex())
            self._selected_action = None
            if hasattr(self, "action_detail"):
                self.action_detail.clear()
            if hasattr(self, "action_save_case_btn"):
                self.action_save_case_btn.setEnabled(False)
        sm.blockSignals(False)
        if self.action_follow.isChecked() and self.action_model.rowCount():
            self.action_list.scrollToBottom()

        total = len(current_actions)
        part = self._current_part_name()
        self.action_count.setToolTip(
            ("当前零件：%s\n只显示这个零件的动作，旧零件记录不在这里显示；原始日志仍保留。" % part)
            if part else "当前未识别到活动零件，右侧动作流为空；原始日志仍保留。"
        )
        if self.action_only_problems.isChecked():
            self.action_count.setText("错误/告警 %d / 动作 %d" % (len(rows), total))
        elif len(rows) != total:
            self.action_count.setText("显示 %d / 动作 %d" % (len(rows), total))
        else:
            self.action_count.setText("动作 %d" % total)

    def _scroll_action_to_latest(self):
        if hasattr(self, "action_list") and self.action_model.rowCount():
            self.action_list.scrollToBottom()

    def on_action_item_changed(self, current, previous):
        if self._action_view_syncing or current is None or not current.isValid():
            return
        action = current.data(Qt.UserRole)
        if isinstance(action, dict):
            self._apply_action_selection(action, sync_tree=True)

    def _apply_action_selection(self, action: dict, sync_tree: bool = True):
        self._selected_action = action
        if hasattr(self, "action_detail"):
            self.action_detail.setPlainText(self._action_detail_text(action))
        if hasattr(self, "action_save_case_btn"):
            can_save = self._action_can_archive_case(action)
            self.action_save_case_btn.setEnabled(can_save)
            self.action_save_case_btn.setToolTip(
                "把当前失败动作的 op/args/错误码/原始日志保存为回归用例（只归档，不自动执行）"
                if can_save else "只有失败/拦截/回滚动作可以存为回归用例")
        if not sync_tree:
            return
        refs = action_log.action_feature_names(action)
        if not refs:
            self._clear_tree_selection()
            self._selected_feature = None
            if hasattr(self, "action_link_hint"):
                self.action_link_hint.setText("该动作不涉及模型特征（只读动作或文档级操作）")
            return
        target_name = refs[0]
        if self._select_feature_in_tree(target_name):
            self._selected_feature = {"name": target_name, "key": ""}
            if hasattr(self, "action_link_hint"):
                self.action_link_hint.setText("动作「%s」→ 特征「%s」" % (action.get("title"), target_name))
        else:
            self._clear_tree_selection()
            if hasattr(self, "action_link_hint"):
                self.action_link_hint.setText(
                    "动作「%s」提到特征「%s」，但左侧当前特征树里没有找到（可能已删除、改名，或属于其他文档）"
                    % (action.get("title"), target_name))

    @staticmethod
    def _action_can_archive_case(action: dict) -> bool:
        if not isinstance(action, dict):
            return False
        status = str(action.get("status") or "").strip().lower()
        if status in ("failed", "guarded", "rolled_back", "error"):
            return True
        raw = action.get("raw") if isinstance(action.get("raw"), dict) else {}
        if raw.get("kind") in ("op", "step") and raw.get("ok") is False:
            return True
        return action_log.action_severity(action) == "error"

    def _on_save_action_case(self):
        action = self._selected_action
        if not self._action_can_archive_case(action):
            self.statusBar().showMessage("当前选中的不是失败动作，无需归档为回归用例")
            return
        try:
            result = regression.save_failed_action(action, self._ui_state_path().parent)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "归档失败用例", "保存回归用例失败：%s" % exc)
            return
        self.statusBar().showMessage(
            "已归档回归用例 %s（%s）→ %s"
            % (result.get("id"), result.get("code") or result.get("op") or "", result.get("path")))
        if hasattr(self, "action_save_case_btn"):
            self.action_save_case_btn.setToolTip("最近归档：%s" % result.get("path"))

    def _select_feature_in_tree(self, feature_name: str) -> bool:
        if not hasattr(self, "ft_tree"):
            return False
        keys = self._ft_keys_by_name.get(str(feature_name or "").strip().lower()) or []
        if not keys:
            return False
        item = self._ft_item_by_key.get(keys[0])
        if item is None:
            return False
        self.ft_tree.blockSignals(True)
        self.ft_tree.clearSelection()
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent_key = self._tree_item_key(parent)
            if parent_key:
                self._ft_expanded_keys.add(parent_key)
            parent = parent.parent()
        self.ft_tree.setCurrentItem(item)
        item.setSelected(True)
        self.ft_tree.scrollToItem(item)
        self.ft_tree.blockSignals(False)
        self._selected_feature = {
            "name": str(item.data(0, Qt.UserRole + 1) or feature_name),
            "key": str(item.data(0, Qt.UserRole) or ""),
        }
        return True

    @staticmethod
    def _tree_item_key(item) -> str:
        if item is None:
            return ""
        return str(item.data(0, Qt.UserRole) or item.data(0, Qt.UserRole + 1) or "")

    def _on_feature_tree_expanded(self, item):
        key = self._tree_item_key(item)
        if key and item.childCount() > 0:
            self._ft_expanded_keys.add(key)

    def _on_feature_tree_collapsed(self, item):
        key = self._tree_item_key(item)
        if key:
            self._ft_expanded_keys.discard(key)

    def expand_all_features(self):
        if not hasattr(self, "ft_tree"):
            return
        self.ft_tree.expandAll()
        self._ft_expanded_keys = {
            key for key, item in self._ft_item_by_key.items()
            if item.childCount() > 0
        }

    def collapse_all_features(self):
        if not hasattr(self, "ft_tree"):
            return
        self.ft_tree.collapseAll()
        self._ft_expanded_keys.clear()

    def _clear_tree_selection(self):
        if not hasattr(self, "ft_tree"):
            return
        self.ft_tree.blockSignals(True)
        self.ft_tree.clearSelection()
        self.ft_tree.setCurrentItem(None)
        self.ft_tree.blockSignals(False)

    def on_feature_tree_selected(self):
        if self._action_view_syncing or not hasattr(self, "ft_tree"):
            return
        items = self.ft_tree.selectedItems()
        if not items:
            return
        item = items[0]
        name = str(item.data(0, Qt.UserRole + 1) or "")
        key = str(item.data(0, Qt.UserRole) or "")
        self._selected_feature = {"key": key, "name": name}
        matches = [a for a in self._action_visible
                   if action_log.action_matches_feature(a, name, key)]
        all_matches = [a for a in self._current_part_actions()
                       if action_log.action_matches_feature(a, name, key)]
        if matches:
            action = matches[-1]
            self._action_view_syncing = True
            sm = self.action_list.selectionModel()
            sm.blockSignals(True)
            for idx, candidate in enumerate(self._action_visible):
                if isinstance(candidate, dict) and candidate.get("id") == action.get("id"):
                    index = self.action_model.index(idx, 0)
                    self.action_list.setCurrentIndex(index)
                    sm.select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
                    self.action_list.scrollTo(index)
                    break
            sm.blockSignals(False)
            self._action_view_syncing = False
            self._apply_action_selection(action, sync_tree=False)
            if hasattr(self, "action_link_hint"):
                extra = "（共 %d 条，显示最新）" % len(matches) if len(matches) > 1 else ""
                self.action_link_hint.setText(
                    "特征「%s」← 动作「%s」%s" % (name, action.get("title"), extra))
        elif all_matches:
            if hasattr(self, "action_link_hint"):
                self.action_link_hint.setText(
                    "特征「%s」关联 %d 条动作，但当前被筛选条件隐藏" % (name, len(all_matches)))
        else:
            self._selected_action = None
            if hasattr(self, "action_save_case_btn"):
                self.action_save_case_btn.setEnabled(False)
            self.action_list.blockSignals(True)
            sm = self.action_list.selectionModel()
            sm.blockSignals(True)
            sm.clearSelection()
            self.action_list.setCurrentIndex(QModelIndex())
            sm.blockSignals(False)
            self.action_list.blockSignals(False)
            if hasattr(self, "action_detail"):
                self.action_detail.setPlainText(
                    "特征「%s」\n\n已加载的日志里没有找到与它关联的 AI 动作；"
                    "可能是手动创建、较早的操作，或者日志已清空。" % name)
            if hasattr(self, "action_link_hint"):
                self.action_link_hint.setText("特征「%s」暂无关联 AI 动作记录" % name)

    def _ft_retry_seconds_left(self) -> float:
        return max(0.0, float(getattr(self, "_ft_retry_not_before", 0.0) or 0.0) - time.monotonic())

    def _arm_feature_tree_retry(self, delay: float | None = None):
        if not hasattr(self, "_ft_refresh_timer"):
            return
        if delay is None:
            delay = self._ft_retry_seconds_left()
        if delay <= 0:
            return
        self._ft_refresh_timer.start(max(50, int(delay * 1000 + 0.999)))

    def _schedule_feature_tree_backoff(self, retry_after=None):
        """特征树读取失败后的指数退避，避免桥接忙时形成 doc_tree 重试风暴。"""
        prev = float(getattr(self, "_ft_retry_delay", 0.0) or 0.0)
        try:
            retry = max(0.0, float(retry_after or 0.0))
        except (TypeError, ValueError):
            retry = 0.0
        base = max(2.0, retry)
        delay = min(20.0, max(base, prev * 1.6 if prev else 0.0))
        self._ft_retry_delay = delay
        self._ft_retry_not_before = time.monotonic() + delay
        self._arm_feature_tree_retry(delay)

    def _schedule_feature_tree_refresh(self, delay: int = 700):
        if not hasattr(self, "_ft_refresh_timer"):
            return
        left = self._ft_retry_seconds_left()
        if left > 0:
            # 退避期里重复触发只维持已排好的重试，不要重置或缩短等待。
            if not self._ft_refresh_timer.isActive():
                self._arm_feature_tree_retry(left)
            return
        self._ft_refresh_timer.start(max(50, int(delay)))

    def refresh_feature_tree(self, manual: bool = False):
        if self._feature_tree_loading:
            if manual:
                self._schedule_feature_tree_refresh(400)
            return
        if not hasattr(self, "client"):
            return
        if manual:
            self._ft_retry_not_before = 0.0
            self._ft_retry_delay = 0.0
            if hasattr(self, "_ft_refresh_timer"):
                self._ft_refresh_timer.stop()
        elif self._ft_retry_seconds_left() > 0:
            if hasattr(self, "_ft_refresh_timer") and not self._ft_refresh_timer.isActive():
                self._arm_feature_tree_retry()
            return
        self._feature_tree_loading = True
        if hasattr(self, "ft_refresh_btn"):
            self.ft_refresh_btn.setEnabled(False)
        if hasattr(self, "ft_sub") and not self._feature_tree_data:
            self.ft_sub.setText("正在读取特征树…")

        def work():
            return self.client.call_op("doc_tree", {}, timeout=25)

        def done(resp):
            self._feature_tree_loading = False
            if hasattr(self, "ft_refresh_btn"):
                self.ft_refresh_btn.setEnabled(True)
            if not isinstance(resp, dict) or not resp.get("ok", False):
                raw = resp if isinstance(resp, dict) else {}
                code = str(raw.get("code") or "")
                msg = str(raw.get("message") or raw.get("msg") or raw.get("hint") or "读取失败")
                self._on_feature_tree_failed(code, msg, raw)
                return
            data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
            if data.get("ok") is False:
                self._on_feature_tree_failed("", str(data.get("message") or "读取失败"), data)
                return
            self._feature_tree_data = data
            self._feature_tree_last_ok = time.time()
            self._ft_retry_not_before = 0.0
            self._ft_retry_delay = 0.0
            self._render_feature_tree()

        def failed(message):
            self._feature_tree_loading = False
            if hasattr(self, "ft_refresh_btn"):
                self.ft_refresh_btn.setEnabled(True)
            self._on_feature_tree_failed("", str(message))

        self.run_async(work, done, failed)

    def _on_feature_tree_failed(self, code: str, message: str, info: dict | None = None):
        info = info if isinstance(info, dict) else {}
        code_u = str(code or "").strip().upper()
        message = str(message or "").strip() or "读取失败"
        if code_u in ("NO_DOC", "NO_ACTIVE_DOC") or "没有活动文档" in message:
            self._feature_tree_data = {}
            self._feature_tree_last_ok = time.time()
            self._ft_retry_not_before = 0.0
            self._ft_retry_delay = 0.0
            if hasattr(self, "ft_title"):
                self.ft_title.setText("未打开零件")
            if hasattr(self, "ft_sub"):
                self.ft_sub.setText("SolidWorks 没有活动文档")
            if hasattr(self, "ft_tree"):
                self.ft_tree.blockSignals(True)
                self.ft_tree.clear()
                self.ft_tree.blockSignals(False)
            self._ft_item_by_key = {}
            self._ft_keys_by_name = {}
            self._ft_expanded_keys.clear()
            if hasattr(self, "action_list"):
                self._render_action_stream()
            return

        busy = (bool(info.get("busy")) or code_u == "BUSY"
                or "桥接忙" in message or "当前在跑" in message or "正在跑" in message)
        current_title = str(self.ft_title.text() or "").strip() if hasattr(self, "ft_title") else ""
        placeholder_titles = ("", "未打开零件", "读取失败", "桥接忙，稍后刷新")
        has_known_doc = bool(self._feature_tree_data) or current_title not in placeholder_titles
        if busy:
            active_op = str(info.get("activeOp") or info.get("op") or "").strip()
            elapsed = info.get("elapsedSec")
            try:
                elapsed_text = "已 %.0fs" % float(elapsed) if elapsed is not None else ""
            except (TypeError, ValueError):
                elapsed_text = ""
            if active_op and elapsed_text:
                detail = "桥接忙（%s 执行中，%s）" % (active_op, elapsed_text)
            elif active_op:
                detail = "桥接忙（%s 执行中）" % active_op
            elif elapsed_text:
                detail = "桥接忙（%s）" % elapsed_text
            else:
                detail = "桥接忙"
            if hasattr(self, "ft_title") and not has_known_doc:
                self.ft_title.setText("桥接忙，稍后刷新")
            if hasattr(self, "ft_sub"):
                self.ft_sub.setText("特征树暂未刷新：%s，稍后自动重试" % detail)
            self._schedule_feature_tree_backoff(info.get("retryAfterSec"))
            if hasattr(self, "action_list"):
                self._render_action_stream()
            return

        if hasattr(self, "ft_title") and not has_known_doc:
            self.ft_title.setText("读取失败")
        if hasattr(self, "ft_sub"):
            self.ft_sub.setText("特征树读取失败：%s" % (message or code or "未知错误")[:100])
        self._schedule_feature_tree_backoff()
        if hasattr(self, "action_list"):
            self._render_action_stream()

    def _render_feature_tree(self):
        if not hasattr(self, "ft_tree"):
            return
        data = self._feature_tree_data or {}
        nodes = data.get("nodes") if isinstance(data.get("nodes"), list) else []
        title = str(data.get("title") or "").strip() or "未打开零件"
        previous_title = self.ft_title.text().strip()
        self.ft_title.setText(title)
        bits: list[str] = []
        if data.get("docType"):
            bits.append(str(data.get("docType")))
        if data.get("count") is not None:
            bits.append("%s 个节点" % data.get("count"))
        bits.append("后台文档" if data.get("active") is False else "当前活动")
        if data.get("truncated"):
            bits.append("树较大，已截断")
        read_at = str(data.get("readAt") or "")
        if read_at:
            bits.append("更新 " + (read_at[11:19] if len(read_at) >= 19 else read_at))
        self.ft_sub.setText(" · ".join(bits))

        previous_expanded = set(self._ft_expanded_keys)
        self.ft_tree.blockSignals(True)
        self.ft_tree.clear()
        self._ft_item_by_key = {}
        self._ft_keys_by_name = {}
        if not nodes:
            placeholder = QTreeWidgetItem(["（空特征树）"])
            placeholder.setFlags(Qt.NoItemFlags)
            self.ft_tree.addTopLevelItem(placeholder)
        else:
            def add_nodes(parent, items):
                for node in items or []:
                    if not isinstance(node, dict):
                        continue
                    key = str(node.get("key") or "")
                    name = str(node.get("name") or "?")
                    kind = str(node.get("kind") or "feature")
                    text = ("◇ " if kind == "sketch" else "◆ ") + name
                    if node.get("suppressed"):
                        text += "（压缩）"
                    item = QTreeWidgetItem(parent, [text])
                    item.setData(0, Qt.UserRole, key)
                    item.setData(0, Qt.UserRole + 1, name)
                    tip = name + " · " + str(node.get("type") or "")
                    if node.get("suppressed"):
                        tip += " · 已压缩"
                    item.setToolTip(0, tip)
                    if key:
                        self._ft_item_by_key[key] = item
                    self._ft_keys_by_name.setdefault(name.strip().lower(), []).append(key)
                    children = node.get("children") or []
                    if children:
                        add_nodes(item, children)

            add_nodes(self.ft_tree, nodes)
            # 默认只显示顶层特征（新节点本身就是折叠的）；特征下挂的草图/子特征
            # 点箭头再展开。自动刷新时保留用户已展开的节点，避免刷新后弹回去。
            valid_expanded = set()
            for key in previous_expanded:
                item = self._ft_item_by_key.get(key)
                if item is not None and item.childCount() > 0:
                    item.setExpanded(True)
                    valid_expanded.add(key)
            self._ft_expanded_keys = valid_expanded
        self.ft_tree.blockSignals(False)

        restore_name = ""
        if isinstance(self._selected_action, dict):
            refs = action_log.action_feature_names(self._selected_action)
            if refs:
                restore_name = refs[0]
        if not restore_name and isinstance(self._selected_feature, dict):
            restore_name = str(self._selected_feature.get("name") or "")
        if restore_name:
            self._select_feature_in_tree(restore_name)
        else:
            self._clear_tree_selection()
        if title != previous_title and hasattr(self, "action_list"):
            self._render_action_stream()

    def _build_agents_page(self) -> QWidget:
        page = QWidget()
        outer = QHBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(8)
        splitter.setStyleSheet("QSplitter::handle { background: transparent; }")
        outer.addWidget(splitter)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        scroll.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        scroll.viewport().setAutoFillBackground(False)
        content = QWidget()
        content.setObjectName("agentScrollContent")
        content.setStyleSheet("#agentScrollContent { background: transparent; }")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)
        scroll.setWidget(content)
        splitter.addWidget(scroll)

        hero = QFrame()
        hero.setObjectName("card")
        hero.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(16, 14, 16, 14)
        hv.setSpacing(6)
        hhead = QHBoxLayout()
        hhead.addWidget(_section_title("Agent 占用与切换"))
        hhead.addStretch(1)
        self.agent_pill = QLabel("探测中")
        self.agent_pill.setObjectName("pill")
        hhead.addWidget(self.agent_pill)
        hv.addLayout(hhead)
        self.agent_summary = QLabel("正在扫描已接入的 SW Forge MCP 连接…")
        self.agent_summary.setStyleSheet("font-size: 17px; font-weight: 800; color: #FFFFFF;")
        self.agent_summary.setWordWrap(True)
        hv.addWidget(self.agent_summary)
        self.agent_sub = _muted("先断开当前占用，再选择目标 Agent 接管。")
        self.agent_sub.setWordWrap(True)
        hv.addWidget(self.agent_sub)
        ctrl = QHBoxLayout()
        self.agent_refresh_btn = _button("重新探测", ghost=True)
        self.agent_refresh_btn.clicked.connect(self._on_agent_refresh)
        ctrl.addWidget(self.agent_refresh_btn)
        self.agent_default_btn = _button("恢复默认（上次连接）", ghost=True)
        self.agent_default_btn.setEnabled(False)
        self.agent_default_btn.setToolTip("锁空闲时，让上次成功占用过 SW Forge 的 Agent 自动接管。")
        self.agent_default_btn.clicked.connect(self._on_agent_restore_default)
        ctrl.addWidget(self.agent_default_btn)
        ctrl.addStretch(1)
        hv.addLayout(ctrl)
        layout.addWidget(hero)

        table_card = QFrame()
        table_card.setObjectName("card")
        tv = QVBoxLayout(table_card)
        tv.setContentsMargins(14, 12, 14, 12)
        tv.setSpacing(8)
        self.agent_table = QTableWidget(0, 5)
        self.agent_table.setHorizontalHeaderLabels(
            ["Agent", "MCP 进程 PID", "占用状态", "探针来源", "操作"])
        self.agent_table.verticalHeader().setVisible(False)
        self.agent_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.agent_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.agent_table.setFocusPolicy(Qt.NoFocus)
        self.agent_table.setAlternatingRowColors(True)
        header = self.agent_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.agent_table.setMinimumHeight(200)
        tv.addWidget(self.agent_table)
        layout.addWidget(table_card)

        note = QFrame()
        note.setObjectName("card")
        nv = QVBoxLayout(note)
        nv.setContentsMargins(14, 10, 14, 10)
        nv.addWidget(_muted(
            "切换顺序：断开连接 → 选择目标接管；「恢复默认」交给上次连接的 Agent，"
            "「关闭连接」会终止该 Agent 的全部 MCP 进程。"
        ))
        layout.addWidget(note)
        layout.addStretch(1)

        guide_card = self._build_guide_card()
        guide_card.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        splitter.addWidget(guide_card)
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([330, 270])

        self._render_agent_state({})
        return page

    def _build_guide_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        gv = QVBoxLayout(card)
        gv.setContentsMargins(16, 14, 16, 14)
        gv.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(_section_title("工作站安装教程"))
        head.addStretch(1)
        gv.addLayout(head)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.guide_combo = QComboBox()
        self.guide_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.guide_combo.setMinimumWidth(100)
        for item in workstation_guides.list_guides():
            self.guide_combo.addItem(item["combo_text"], item["id"])
        self.guide_combo.currentIndexChanged.connect(self._on_guide_changed)
        tools.addWidget(self.guide_combo, 1)
        self.guide_open_btn = _button("打开原文档", ghost=True)
        self.guide_open_btn.setMinimumHeight(32)
        self.guide_open_btn.clicked.connect(self._on_guide_open)
        tools.addWidget(self.guide_open_btn)
        gv.addLayout(tools)

        self.guide_status = _muted("选择工作站，查看首次接入 SW Forge 的完整步骤。")
        self.guide_status.setWordWrap(True)
        gv.addWidget(self.guide_status)

        plan_hint = _muted(
            "右侧不展示原文，点按钮一键复制部署方案；因输入字数有限，已拆成 3 段。"
        )
        plan_hint.setWordWrap(True)
        gv.addWidget(plan_hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.plan_mcp_btn = _button("① MCP 配置", ghost=True)
        self.plan_mcp_btn.clicked.connect(lambda: self._copy_plan("mcp"))
        row.addWidget(self.plan_mcp_btn, 1)
        self.plan_skill_btn = _button("② 技能同步", ghost=True)
        self.plan_skill_btn.clicked.connect(lambda: self._copy_plan("skill"))
        row.addWidget(self.plan_skill_btn, 1)
        self.plan_check_btn = _button("③ 验收清单", ghost=True)
        self.plan_check_btn.clicked.connect(lambda: self._copy_plan("checklist"))
        row.addWidget(self.plan_check_btn, 1)
        gv.addLayout(row)

        self.plan_all_btn = _button("推荐 · 全部安装", primary=True)
        self.plan_all_btn.setMinimumHeight(40)
        self.plan_all_btn.clicked.connect(lambda: self._copy_plan("all"))
        gv.addWidget(self.plan_all_btn)

        self._guide_items = {item["id"]: item for item in workstation_guides.list_guides()}
        self._guide_current_path = None
        if self.guide_combo.count():
            self._on_guide_changed(0)
        return card

    def _on_guide_changed(self, index: int):
        station_id = self.guide_combo.itemData(index) if index >= 0 else ""
        guide = workstation_guides.load_guide(str(station_id or ""))
        self._guide_current_path = guide.get("path")
        label = guide.get("label") or str(station_id or "工作站")
        if guide.get("available"):
            self.guide_status.setText(
                "当前教程：%s　｜　状态：%s　｜　来源：docs/workstation-guides/%s"
                % (label, guide.get("status") or "已完成", guide.get("filename") or "")
            )
        else:
            self.guide_status.setText(
                "当前教程：%s　｜　状态：%s　｜　把教程写入 docs/workstation-guides/%s 后会自动显示"
                % (label, guide.get("status") or "待补充", guide.get("filename") or "")
            )
        plan = workstation_guides.deployment_plan(station_id)
        self._guide_plan = plan
        self.guide_open_btn.setEnabled(bool(self._guide_current_path))

    def _copy_plan(self, part: str):
        plan = getattr(self, "_guide_plan", None) or {}
        text = str(plan.get(part) or "")
        if not text:
            self.statusBar().showMessage("该部署方案暂不可用", 3000)
            return
        cb = QApplication.clipboard()
        cb.setText(text, QClipboard.Mode.Clipboard)
        name = {"mcp": "MCP 配置", "skill": "技能同步", "checklist": "验收清单", "all": "全部部署方案"}.get(part, part)
        self.statusBar().showMessage("已复制%s到剪贴板" % name, 3000)

    def _on_guide_open(self):
        path = self._guide_current_path
        if path is None:
            return
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "ForgeDock", "无法打开教程文档：%s" % exc)

    def _agent_display_label(self, agent_id: str) -> str:
        for agent in (self._last_agent_snapshot or {}).get("agents") or []:
            if agent.get("id") == agent_id:
                return str(agent.get("label") or agent_id)
        return str(backend._AGENT_LABELS.get(agent_id, agent_id))

    def _render_agent_state(self, snap: dict):
        self._last_agent_snapshot = snap or {}
        snap = self._last_agent_snapshot
        agents = snap.get("agents") or []
        sw_online = bool(snap.get("solidworksRunning", True))
        last_agent = str(snap.get("lastAgent") or "")
        switch_req = snap.get("switchRequest") or {}
        hold = bool(switch_req.get("hold"))
        if self._agent_busy:
            self.agent_pill.setText("处理中")
            self.agent_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["warn"])
        elif not sw_online:
            self.agent_pill.setText("SW 离线")
            self.agent_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["err"])
        elif snap.get("primaryLabel"):
            self.agent_pill.setText("占用中")
            self.agent_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["ok"])
        elif hold:
            self.agent_pill.setText("待选择")
            self.agent_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["warn"])
        elif agents:
            self.agent_pill.setText("待命")
            self.agent_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["warn"])
        else:
            self.agent_pill.setText("未检测到")
            self.agent_pill.setStyleSheet("background: #2A3C5A; color: #C9D6E8;")

        sw_text = "SolidWorks 在线" if sw_online else "SolidWorks 离线"
        if snap.get("primaryLabel"):
            pid = snap.get("lockPid") or "?"
            self.agent_summary.setText("%s · 当前占用：%s（PID %s）" % (sw_text, snap.get("primaryLabel"), pid))
        elif hold:
            self.agent_summary.setText("%s · 已断开占用，请选择要接管的 Agent" % sw_text)
        elif agents:
            self.agent_summary.setText("%s · 检测到 %d 个 Agent" % (sw_text, len(agents)))
        elif snap.get("generatedAt"):
            self.agent_summary.setText("%s · 未检测到 Agent" % sw_text)
        else:
            self.agent_summary.setText("正在扫描在线 Agent 与 SolidWorks…")

        if agents:
            parts = []
            for agent in agents:
                state = agent.get("state") or ("占用中" if agent.get("primary") else "待命")
                tag = " · 上次连接" if agent.get("lastConnected") else ""
                parts.append("%s（%s%s）" % (agent.get("label"), state, tag))
            self.agent_sub.setText("已识别：" + "　｜　".join(parts))
        else:
            self.agent_sub.setText("未识别到在线 Agent；请先启动宿主程序与 SW Forge MCP。")

        rows = []
        for agent in agents:
            rows.append({
                "id": agent.get("id"), "label": agent.get("label"),
                "pids": list(agent.get("pids") or []), "primary": bool(agent.get("primary")),
                "state": agent.get("state"), "probe": agent.get("probe"),
                "configured": bool(agent.get("configured")),
            })
        sig = json.dumps({
            "rows": rows, "busy": bool(self._agent_busy), "sw": sw_online,
            "last": last_agent, "hold": hold,
        }, ensure_ascii=False, sort_keys=True)
        if sig == self._agent_view_sig:
            return
        self._agent_view_sig = sig

        table = self.agent_table
        table.setRowCount(len(agents))
        for row_idx, agent in enumerate(agents):
            label = str(agent.get("label") or "未知 Agent")
            pids = ", ".join(str(p) for p in (agent.get("pids") or []))
            primary = bool(agent.get("primary"))
            state = str(agent.get("state") or ("占用中" if primary else "待命"))
            if agent.get("lastConnected"):
                state += " · 上次连接"
            table.setItem(row_idx, 0, QTableWidgetItem(label))
            table.setItem(row_idx, 1, QTableWidgetItem(pids or "—"))
            status_item = QTableWidgetItem(state)
            color_key = "ok" if primary else ("warn" if not agent.get("configured") else "muted")
            status_item.setForeground(QColor(theme.COLORS[color_key]))
            table.setItem(row_idx, 2, status_item)
            table.setItem(row_idx, 3, QTableWidgetItem(str(agent.get("probe") or "进程扫描")))
            table.setRowHeight(row_idx, 48)

            actions = QWidget()
            av = QHBoxLayout(actions)
            av.setContentsMargins(4, 2, 4, 2)
            av.setSpacing(6)
            if primary:
                main_btn = _button("断开连接", danger=True)
                main_btn.setMinimumHeight(30)
                if not self._agent_busy and sw_online:
                    main_btn.clicked.connect(lambda checked=False: self._on_agent_disconnect())
                else:
                    main_btn.setEnabled(False)
            elif pids:
                main_btn = _button("切换给 " + label, primary=True)
                main_btn.setMinimumHeight(30)
                if not self._agent_busy and sw_online:
                    main_btn.clicked.connect(
                        lambda checked=False, aid=str(agent.get("id") or ""): self._on_agent_switch(aid))
                else:
                    main_btn.setEnabled(False)
            else:
                main_btn = _button("未配置" if not agent.get("configured") else "未连接", ghost=True)
                main_btn.setMinimumHeight(30)
                main_btn.setEnabled(False)
            av.addWidget(main_btn)
            stop_btn = _button("关闭连接", danger=True)
            stop_btn.setMinimumHeight(30)
            if self._agent_busy or not sw_online or not pids:
                stop_btn.setEnabled(False)
            else:
                stop_btn.clicked.connect(
                    lambda checked=False, aid=str(agent.get("id") or ""): self._on_agent_stop(aid))
            av.addWidget(stop_btn)
            table.setCellWidget(row_idx, 4, actions)

        has_default = any(a.get("id") == last_agent and a.get("pids") for a in agents)
        self.agent_default_btn.setEnabled(
            not self._agent_busy and sw_online and not snap.get("lockPid") and has_default
        )
        self.agent_refresh_btn.setEnabled(not self._agent_busy)

    def _apply_agent_snapshot(self, snap: dict):
        self._render_agent_state(snap)

    def _on_agent_refresh(self):
        if self._agent_busy:
            return
        self.agent_refresh_btn.setEnabled(False)
        self.statusBar().showMessage("正在探测已接入的 SW Forge MCP…")
        self.run_async(
            backend.agent_snapshot, self._apply_agent_snapshot, self._on_agent_action_error,
            lambda: self.agent_refresh_btn.setEnabled(not self._agent_busy),
        )

    def _on_agent_disconnect(self):
        if self._agent_busy:
            return
        self._agent_busy = True
        self._render_agent_state(self._last_agent_snapshot)
        self.statusBar().showMessage("正在断开当前 SW Forge 占用…")
        self.run_async(
            backend.disconnect_current,
            self._on_agent_action_done,
            self._on_agent_action_error,
            self._on_agent_action_finished,
        )

    def _on_agent_restore_default(self):
        if self._agent_busy:
            return
        self._agent_busy = True
        self._render_agent_state(self._last_agent_snapshot)
        self.statusBar().showMessage("正在恢复上次连接的 Agent…")
        self.run_async(
            backend.ensure_default_owner,
            self._on_agent_action_done,
            self._on_agent_action_error,
            self._on_agent_action_finished,
        )

    def _on_agent_switch(self, agent_id: str):
        if self._agent_busy or not agent_id:
            return
        label = self._agent_display_label(agent_id)
        self._agent_busy = True
        self._render_agent_state(self._last_agent_snapshot)
        self.statusBar().showMessage("正在把 SW Forge 占用切换到 %s…" % label)
        self.run_async(
            lambda: backend.switch_to_agent(agent_id),
            self._on_agent_action_done,
            self._on_agent_action_error,
            self._on_agent_action_finished,
        )

    def _on_agent_stop(self, agent_id: str):
        if self._agent_busy or not agent_id:
            return
        label = self._agent_display_label(agent_id)
        answer = QMessageBox.question(
            self, "关闭 Agent 连接",
            "将终止 %s 的所有 SW Forge MCP 进程，确定关闭？" % label,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._agent_busy = True
        self._render_agent_state(self._last_agent_snapshot)
        self.statusBar().showMessage("正在关闭 %s 的 MCP 连接…" % label)
        self.run_async(
            lambda: backend.stop_agent(agent_id),
            self._on_agent_action_done,
            self._on_agent_action_error,
            self._on_agent_action_finished,
        )

    def _on_agent_action_done(self, result: dict):
        if not isinstance(result, dict):
            return
        if result.get("snapshot"):
            self._render_agent_state(result.get("snapshot"))
        msg = str(result.get("message") or result.get("error") or "")
        if msg:
            self.statusBar().showMessage(msg)
        if not result.get("ok") and result.get("error"):
            QMessageBox.warning(self, "ForgeDock", str(result.get("error")))

    def _on_agent_action_error(self, message: str):
        self.statusBar().showMessage("Agent 操作失败：%s" % message[:160])

    def _on_agent_action_finished(self):
        self._agent_busy = False
        self._render_agent_state(self._last_agent_snapshot)

    def _build_tree_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        toolbar = QFrame()
        toolbar.setObjectName("card")
        tv = QVBoxLayout(toolbar)
        tv.setContentsMargins(12, 10, 12, 10)
        tv.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.tree_view_combo = QComboBox()
        self.tree_view_combo.addItem("能力包视图", "packages")
        self.tree_view_combo.addItem("架构分层", "arch")
        self.tree_view_combo.setFixedWidth(112)
        self.tree_view_combo.setToolTip(
            "能力包视图：8 个能力包 → 分组 → 能力项\n"
            "架构分层：L0 → L1 → SH → L2 → L3 → L4")
        self.tree_view_combo.currentIndexChanged.connect(self._on_tree_view_changed)
        row1.addWidget(self.tree_view_combo)
        self.tree_search = QLineEdit()
        self.tree_search.setPlaceholderText("搜索技能名 / op / 说明…")
        self.tree_search.setFixedWidth(250)
        row1.addWidget(self.tree_search)
        self.tree_pkg_combo = QComboBox()
        self.tree_pkg_combo.setFixedWidth(196)
        row1.addWidget(self.tree_pkg_combo)
        self.tree_only_risk = QCheckBox("只看风险项")
        self.tree_only_risk.setToolTip("只看 beta / op-only / 版本不适配")
        row1.addWidget(self.tree_only_risk)
        self.tree_heat_check = QCheckBox("频次热力")
        self.tree_heat_check.setToolTip("开发者模式可用：按成功 / 失败次数给能力项着色并显示角标")
        self.tree_heat_check.setVisible(False)
        self.tree_heat_check.toggled.connect(self._on_tree_heat_toggled)
        row1.addWidget(self.tree_heat_check)
        self.tree_heat_mode = QComboBox()
        self.tree_heat_mode.addItem("成功频次", "success")
        self.tree_heat_mode.addItem("失败次数", "failure")
        self.tree_heat_mode.setMinimumWidth(112)
        self.tree_heat_mode.setToolTip("切换热力指标：成功 / 失败")
        self.tree_heat_mode.setVisible(False)
        self.tree_heat_mode.currentIndexChanged.connect(self._on_tree_heat_mode_changed)
        row1.addWidget(self.tree_heat_mode)
        self.tree_heat_range = QComboBox()
        self.tree_heat_range.addItem("近7天", "7")
        self.tree_heat_range.addItem("近30天", "30")
        self.tree_heat_range.addItem("累计", "all")
        self.tree_heat_range.setMinimumWidth(96)
        self.tree_heat_range.setToolTip("统计范围：近7天 / 近30天 / 累计")
        self.tree_heat_range.setVisible(False)
        self.tree_heat_range.currentIndexChanged.connect(self._on_tree_heat_range_changed)
        row1.addWidget(self.tree_heat_range)
        self.tree_wide_check = QCheckBox("横向铺开")
        self.tree_wide_check.setToolTip("关闭按窗口换行，画布按内容横向展开")
        self.tree_wide_check.toggled.connect(self._on_tree_wide_toggled)
        row1.addWidget(self.tree_wide_check)
        row1.addStretch(1)
        self.tree_expand_btn = _button("展开全部", ghost=True)
        self.tree_collapse_btn = _button("折叠全部", ghost=True)
        self.tree_reload_btn = _button("重新读取", ghost=True)
        for btn in (self.tree_expand_btn, self.tree_collapse_btn, self.tree_reload_btn):
            btn.setMinimumHeight(32)
            row1.addWidget(btn)
        tv.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self.tree_legend_pkg = QLabel(
            "<span style='color:#42D392'>●</span> stable　"
            "<span style='color:#FF9E3D'>●</span> beta　"
            "<span style='color:#5AA7FF'>●</span> op-only　"
            "<span style='color:#8EA3C2'>●</span> experimental / 版本不适配　"
            "<span style='color:#A78BFA'>●</span> MCP　"
            "<span style='color:#FFD166'>✂</span> 已优化"
        )
        self.tree_legend_pkg.setStyleSheet("font-size: 11px; color: #B9C8DF;")
        row2.addWidget(self.tree_legend_pkg)
        self.tree_legend_arch = QLabel(
            "<span style='color:#A78BFA'>●</span> COM 名字　"
            "<span style='color:#7C93B5'>●</span> 模块文件　"
            "<span style='color:#5AA7FF'>●</span> op　"
            "<span style='color:#42D392'>●</span> 工具　"
            "<span style='color:#FF9E3D'>●</span> beta 工具　"
            "<span style='color:#8EA3C2'>●</span> 契约段　"
            "<span style='color:#FFD166'>✂</span> 已优化"
        )
        self.tree_legend_arch.setStyleSheet("font-size: 11px; color: #B9C8DF;")
        self.tree_legend_arch.setToolTip(
            "点模块 / op 项看跨层 import 出边；按调用链归因调用频次")
        self.tree_legend_arch.setVisible(False)
        row2.addWidget(self.tree_legend_arch)
        self.tree_heat_legend = QLabel(
            "<span style='color:#8EA3C2'>成功频次：</span>"
            "<span style='color:#FF6B9D'>●</span> 100+　"
            "<span style='color:#C77BFF'>●</span> 40–99　"
            "<span style='color:#8B7BFF'>●</span> 10–39　"
            "<span style='color:#5B8DEF'>●</span> 1–9　"
            "<span style='color:#5E708A'>●</span> 0"
        )
        self.tree_heat_legend.setStyleSheet("font-size: 11px; color: #B9C8DF;")
        self.tree_heat_legend.setToolTip(
            "成功调用档位：0 / 1–9 / 10–39 / 40–99 / 100+")
        self.tree_heat_legend.setVisible(False)
        row2.addWidget(self.tree_heat_legend)
        self.tree_web_btn = _button("网页查看", ghost=True)
        self.tree_web_btn.setMinimumHeight(28)
        self.tree_web_btn.setToolTip(
            "用系统浏览器打开本地能力视图网页（仅监听 127.0.0.1）")
        self.tree_web_btn.clicked.connect(self._open_tree_web)
        row2.addWidget(self.tree_web_btn)
        row2.addStretch(1)
        self.tree_live_label = QLabel("实时刷新：待机")
        self.tree_live_label.setStyleSheet("font-size: 11px; color: #8EA3C2;")
        row2.addWidget(self.tree_live_label)
        tv.addLayout(row2)
        layout.addWidget(toolbar)

        tree_body = QHBoxLayout()
        tree_body.setSpacing(10)
        self.tree_scroll = QScrollArea()
        self.tree_scroll.setWidgetResizable(True)
        self.tree_scroll.setFrameShape(QFrame.NoFrame)
        self.tree_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree_scroll.setStyleSheet(
            "QScrollArea { background: #0B1220; border: 1px solid #23324D; border-radius: 12px; }"
        )
        self.tree_canvas = skilltree.SkillTreeCanvas()
        self.tree_scroll.setWidget(self.tree_canvas)
        tree_body.addWidget(self.tree_scroll, 1)

        detail_card = QFrame()
        detail_card.setObjectName("card")
        detail_card.setFixedWidth(320)
        dv = QVBoxLayout(detail_card)
        dv.setContentsMargins(16, 14, 16, 14)
        dv.setSpacing(10)
        dhead = QHBoxLayout()
        dhead.setSpacing(8)
        dbar = QFrame()
        dbar.setFixedSize(3, 14)
        dbar.setStyleSheet("background:#FF7A1A; border:none; border-radius:1px;")
        self.tree_detail_title = QLabel("架构视图说明")
        self.tree_detail_title.setStyleSheet("font-size:13px; font-weight:800; color:#E8F0FB;")
        dhead.addWidget(dbar)
        dhead.addWidget(self.tree_detail_title)
        dhead.addStretch(1)
        dv.addLayout(dhead)
        dline = QFrame()
        dline.setFrameShape(QFrame.HLine)
        dline.setStyleSheet("background:#23324D; border:none; max-height:1px;")
        dv.addWidget(dline)
        self.tree_detail = QLabel("")
        self.tree_detail.setTextFormat(Qt.RichText)
        self.tree_detail.setWordWrap(True)
        self.tree_detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.tree_detail.setStyleSheet("font-size: 12px; color: #C9D6E8;")
        dv.addWidget(self.tree_detail, 0, Qt.AlignTop)
        dv.addStretch(1)
        tree_body.addWidget(detail_card)
        layout.addLayout(tree_body, 1)

        self.tree_search.textChanged.connect(self._on_tree_search_changed)
        self.tree_only_risk.toggled.connect(self._on_tree_risk_toggled)
        self.tree_pkg_combo.currentIndexChanged.connect(self._on_tree_pkg_changed)
        self.tree_expand_btn.clicked.connect(lambda: self.tree_canvas.set_collapsed_all(False))
        self.tree_collapse_btn.clicked.connect(lambda: self.tree_canvas.set_collapsed_all(True))
        self.tree_reload_btn.clicked.connect(lambda: self._reload_tree_data(force=True))
        self.tree_canvas.detailChanged.connect(self._on_tree_detail)

        self._tree_data = None
        self._tree_current_leaf = None
        self._apply_tree_view_chrome()
        self._load_tree_data_contract()
        return page

    def _apply_tree_data(self, data):
        self._tree_data = data
        combo = self.tree_pkg_combo
        previous = combo.currentData() or "all"
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("%s · %d" % (data.get("filterAllLabel") or "全部能力包",
                                   data["counts"]["leaves"]), "all")
        for pkg in data["packages"]:
            combo.addItem("%s · %s (%d)" % (pkg["badge"], pkg.get("label") or pkg["title"],
                                           pkg["counts"]["total"]), pkg["key"])
        idx = combo.findData(previous)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        self.tree_canvas.set_query(self.tree_search.text())
        self.tree_canvas.set_only_risk(self.tree_only_risk.isChecked())
        self.tree_canvas.set_package_filter(combo.currentData() or "all")
        self.tree_canvas.set_data(data)
        self._on_tree_detail(None)
        self._sync_tree_head_card()

    def _tree_view(self) -> str:
        if hasattr(self, "tree_view_combo"):
            return str(self.tree_view_combo.currentData() or "packages")
        return "packages"

    def _on_tree_view_changed(self, _index: int):
        self.statusBar().showMessage(
            "能力视图：%s" % ("架构分层（L0 COM → L1 → SH → L2 → L3 → L4）"
                            if self._tree_view() == "arch" else "能力包"))
        self._apply_tree_view_chrome()
        self._reload_tree_data(force=True)

    def _load_tree_data_contract(self):
        usage = self._tree_web_usage_snapshot()
        try:
            if self._tree_view() == "arch":
                data = skilltree.load_arch_data(backend.REPO_ROOT, usage=usage)
            else:
                data = skilltree.load_tree_data(
                    backend.REPO_ROOT / "contract.json", backend.REPO_ROOT / "package.json",
                    usage=usage)
        except Exception as exc:  # noqa: BLE001
            self._tree_data = None
            self.tree_canvas.set_data(None)
            self.tree_detail.setText(
                "<span style='color:#FF5C6C'>读取 contract.json 失败：%s</span>" % html_escape(str(exc)))
            return
        self._apply_tree_data(data)

    def _tree_web_usage_snapshot(self):
        snapshot = getattr(self, "_usage_snapshot", None)
        if isinstance(snapshot, dict) and snapshot:
            return snapshot
        counter = getattr(self, "_usage_counter", None)
        if counter is not None:
            try:
                return counter.snapshot()
            except Exception:  # noqa: BLE001
                pass
        return {}

    def _open_tree_web(self):
        try:
            server = getattr(self, "_tree_web_server", None)
            if server is None:
                server = web_tree.TreeWebServer(
                    backend.REPO_ROOT,
                    usage_provider=self._tree_web_usage_snapshot,
                    initial_view=self._tree_view(),
                    initial_data=getattr(self, "_tree_data", None),
                )
                self._tree_web_server = server
            url = server.start()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "ForgeDock", "启动能力视图网页服务失败：%s" % exc)
            return
        params = ["view=overview"]
        if self._tree_heat_active():
            mode = self.tree_heat_mode.currentData() if hasattr(self, "tree_heat_mode") else "success"
            params.extend(["heat=1", "mode=%s" % (mode or "success"),
                           "range=%s" % self._tree_heat_range_key()])
        target = "%s?%s" % (url, "&".join(params))
        try:
            QDesktopServices.openUrl(QUrl(target))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "ForgeDock", "打开浏览器失败：%s\n可手动访问 %s" % (exc, url))
            return
        self.statusBar().showMessage("能力视图网页已在浏览器打开：%s" % url)

    def _stop_tree_web(self):
        server = getattr(self, "_tree_web_server", None)
        if server is not None:
            try:
                server.stop()
            except Exception:  # noqa: BLE001
                pass
            self._tree_web_server = None

    def _tree_signature(self):
        try:
            sig = devscan.local_signature(backend.REPO_ROOT)
        except Exception:  # noqa: BLE001
            return None
        try:
            st = (backend.REPO_ROOT / "package.json").stat()
            sig += "|package.json|%s|%s" % (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
        return sig

    def _on_tree_page_shown(self):
        if hasattr(self, "_tree_timer") and not self._tree_timer.isActive():
            self._tree_timer.start()
        if self._dev_mode:
            self._poll_usage_stats()
        self._reload_tree_data(force=True)

    def _poll_tree_changes(self):
        if self.stack.currentIndex() != 4 or self._tree_scanning or self._tree_sig_scanning:
            return
        self._tree_sig_scanning = True

        def work():
            return self._tree_signature()

        def done(sig):
            self._tree_sig_scanning = False
            if self.stack.currentIndex() != 4 or sig is None:
                return
            now = time.monotonic()
            if self._tree_last_sig is None:
                self._tree_last_sig = sig
                return
            if sig != self._tree_last_sig:
                self._tree_last_sig = sig
                self._tree_pending_at = now
            if self._tree_pending_at is not None and now - self._tree_pending_at >= 0.35:
                self._tree_pending_at = None
                self._reload_tree_data()

        def failed(_msg):
            self._tree_sig_scanning = False

        self.run_async(work, done, failed)

    def _reload_tree_data(self, force: bool = False):
        if self.stack.currentIndex() != 4 and not force:
            return
        if self._tree_scanning:
            return
        self._tree_scanning = True
        if hasattr(self, "tree_reload_btn"):
            self.tree_reload_btn.setEnabled(False)
        if hasattr(self, "tree_live_label"):
            self.tree_live_label.setText("实时刷新：扫描中…")

        def work():
            sig = self._tree_signature()
            usage = self._tree_web_usage_snapshot()
            if self._tree_view() == "arch":
                data = skilltree.load_arch_data(backend.REPO_ROOT, usage=usage)
            else:
                data = skilltree.load_tree_data_live(backend.REPO_ROOT, usage=usage)
            return data, sig

        def done(result):
            data, sig = result
            self._tree_scanning = False
            if hasattr(self, "tree_reload_btn"):
                self.tree_reload_btn.setEnabled(True)
            self._tree_last_sig = sig
            self._tree_pending_at = None
            self._apply_tree_data(data)
            if hasattr(self, "tree_live_label"):
                self.tree_live_label.setText("实时刷新：已同步 " + time.strftime("%H:%M:%S"))
            c = data.get("counts") or {}
            if data.get("mode") == "arch":
                self.statusBar().showMessage(
                    "架构分层已实时刷新：%s 层 / %s 个节点" % (c.get("packages", 0), c.get("leaves", 0)))
            else:
                self.statusBar().showMessage(
                    "能力视图已实时刷新：%s 工具 / %s op" % (c.get("tools", 0), c.get("ops", 0)))

        def failed(msg):
            self._tree_scanning = False
            if hasattr(self, "tree_reload_btn"):
                self.tree_reload_btn.setEnabled(True)
            self._tree_pending_at = None
            if hasattr(self, "tree_live_label"):
                self.tree_live_label.setText("实时刷新：失败（保留上次）")
            self.statusBar().showMessage("能力视图实时刷新失败，保留上次结果：%s" % str(msg)[:140])

        self.run_async(work, done, failed)

    def _on_tree_search_changed(self, text: str):
        self.tree_canvas.set_query(text)

    def _on_tree_risk_toggled(self, checked: bool):
        self.tree_canvas.set_only_risk(checked)

    def _on_tree_pkg_changed(self, _index: int):
        self.tree_canvas.set_package_filter(self.tree_pkg_combo.currentData() or "all")

    def _on_tree_wide_toggled(self, checked):
        wide = bool(checked)
        if hasattr(self, "tree_canvas"):
            self.tree_canvas.set_wide(wide)
        if hasattr(self, "tree_scroll"):
            self.tree_scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarAsNeeded if wide else Qt.ScrollBarAlwaysOff)
        self.statusBar().showMessage(
            "能力视图：横向铺开%s（名称不换行，画布按内容变宽）" % ("已开启" if wide else "已关闭"))

    def _tree_heat_active(self) -> bool:
        # 架构视图也有频次：op 叶与工具叶吃调用次数（usagestats 记的是 op 名，
        # 工具叶按它暴露的全部 op 求和）；COM 名字 / 模块文件 / 契约段没有频次语义，
        # 由叶上的 heat=False 标记，热力下保持原色不进分母。
        return bool(getattr(self, "_dev_mode", False)
                    and hasattr(self, "tree_heat_check")
                    and self.tree_heat_check.isChecked())

    def _tree_heat_range_key(self) -> str:
        key = (self.tree_heat_range.currentData()
               if hasattr(self, "tree_heat_range") else "7") or "7"
        return key if key in skilltree.HEAT_RANGE_LABELS else "7"

    def _sync_tree_usage(self):
        """把当前时间窗的成功频次/失败统计同步给技能树；总累计快照仍保留。"""
        if not hasattr(self, "tree_canvas"):
            return
        active = self._tree_heat_active()
        snapshot = self._usage_snapshot or {}
        tree_data = self._tree_data if isinstance(self._tree_data, dict) else {}
        packages = tree_data.get("packages")
        beta_marked = False
        if isinstance(packages, list):
            beta_marked = bool(slim_marks.apply_beta_marks(
                packages, snapshot if snapshot else None).get("available"))
            summary = skilltree.summarize_judged(packages)
            counts = tree_data.get("counts")
            if isinstance(counts, dict):
                for key in ("stable", "beta", "experimental", "toolStable", "toolBeta",
                            "opStable", "opBeta", "opExp", "opOnlyStable", "opOnlyBeta",
                            "opOnlyExp"):
                    counts[key] = summary[key]
        range_key = self._tree_heat_range_key()
        windows = snapshot.get("windows") if isinstance(snapshot.get("windows"), dict) else {}
        view = windows.get(range_key) if isinstance(windows.get(range_key), dict) else snapshot
        usage = skilltree.normalize_usage(view) if active else {}
        failures = skilltree.normalize_failures(view) if active else {}
        mode = (self.tree_heat_mode.currentData()
                if hasattr(self, "tree_heat_mode") else "success") or "success"
        self.tree_canvas.apply_heat_state(
            usage=usage, failures=failures, mode=mode, heatmap=active,
            range_key=range_key)
        if beta_marked:
            self.tree_canvas.relayout(force=True)
        else:
            self.tree_canvas.update()
        if hasattr(self, "tree_heat_legend"):
            failure_mode = str(mode).lower().startswith("fail")
            range_label = skilltree.HEAT_RANGE_LABELS.get(range_key, "累计")
            bins = skilltree.heat_bin_labels(mode, range_key)
            styles = skilltree.FAIL_HEAT_STYLES if failure_mode else skilltree.HEAT_STYLES
            title = "失败热力" if failure_mode else "%s成功频次" % range_label
            spans = ["<span style='color:#8EA3C2'>%s：</span>" % title]
            for hs, label in zip(reversed(styles), reversed(bins)):
                spans.append("<span style='color:%s'>●</span> %s　"
                             % (hs["bar"], html_escape(label)))
            self.tree_heat_legend.setText("".join(spans).rstrip("　"))
            self.tree_heat_legend.setToolTip(
                "时间范围：%s（累计总账保留）｜%s次数档位：%s；"
                "条目底细条随档位增长，悬停/详情同时显示累计次数"
                % (range_label, "失败/拦截" if failure_mode else "成功", " / ".join(bins)))
            self.tree_heat_legend.setVisible(active)

    def _on_tree_heat_mode_changed(self, _index: int):
        self._sync_tree_usage()
        if hasattr(self, "tree_detail"):
            self._on_tree_detail(getattr(self, "_tree_current_leaf", None))
        mode = self.tree_heat_mode.currentData() if hasattr(self, "tree_heat_mode") else "success"
        self.statusBar().showMessage(
            "能力视图热力指标：%s" % ("失败/拦截次数" if mode == "failure" else "成功调用次数"))

    def _on_tree_heat_range_changed(self, _index: int):
        self._sync_tree_usage()
        if hasattr(self, "tree_detail"):
            self._on_tree_detail(getattr(self, "_tree_current_leaf", None))
        label = skilltree.HEAT_RANGE_LABELS.get(self._tree_heat_range_key(), "近7天")
        self.statusBar().showMessage("能力视图热力时间范围：%s（累计总账保留）" % label)

    def _on_tree_heat_toggled(self, checked: bool):
        if checked and not self._dev_mode:
            self.tree_heat_check.blockSignals(True)
            self.tree_heat_check.setChecked(False)
            self.tree_heat_check.blockSignals(False)
            return
        for widget_name in ("tree_heat_mode", "tree_heat_range"):
            if hasattr(self, widget_name):
                getattr(self, widget_name).setEnabled(bool(checked))
        self._sync_tree_usage()
        if hasattr(self, "tree_detail"):
            self._on_tree_detail(getattr(self, "_tree_current_leaf", None))
        self.statusBar().showMessage("能力视图频次热力已开启" if checked else "能力视图频次热力已关闭")

    def _snapshot_tool_count(self, field: str, name: str) -> int:
        target = str(name or "").strip().lower()
        if not target:
            return 0
        for row in (self._usage_snapshot or {}).get(field) or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("name") or "").strip().lower() == target:
                return max(0, int(row.get("count") or 0))
        return 0

    def _snapshot_leaf_count(self, field: str, leaf) -> int:
        """累计快照里该叶的次数：工具叶按它暴露的全部 op 求和，其余按名字查。"""
        if not isinstance(leaf, dict):
            return 0
        names = [str(x) for x in (leaf.get("ops") or []) if str(x).strip()]
        if not names:
            names = [str(leaf.get("name") or "")]
        return sum(self._snapshot_tool_count(field, nm) for nm in names)

    def _arch_edge_html(self, leaf) -> str:
        """详情条第二行：该叶所属文件的跨层 import 出边 + 未登记穿透。只读，不改契约。"""
        try:
            info = skilltree.layer_edges_of(backend.REPO_ROOT, leaf)
        except Exception as exc:  # noqa: BLE001
            return "<span style='color:#7F91AD'>跨层边读取失败：%s</span>" % html_escape(str(exc))
        if not info.get("ok"):
            return "<span style='color:#7F91AD'>跨层边：%s</span>" % html_escape(
                info.get("reason") or "不适用")
        chunks = []
        for key in skilltree.EDGE_ORDER:
            n = int((info.get("out") or {}).get(key) or 0)
            if not n:
                continue
            if key == "COM":
                color = "#FF9E3D"
            elif key in ("L1", "SH"):
                color = "#42D392"
            else:
                color = "#B9C8DF"
            chunks.append("<span style='color:%s'>%s %d</span>"
                          % (color, html_escape(key), n))
        head = ("<span style='color:#8EA3C2'>跨层出边</span> "
                + (" · ".join(chunks) if chunks else "无"))
        targets = info.get("targets") or []
        if targets:
            head += "　<span style='color:#7F91AD'>主要依赖：%s</span>" % html_escape(
                "、".join("%s ×%d" % (m, n) for m, n in targets[:4]))
        cats = info.get("cats") or {}
        cats_open = info.get("catsOpen") or {}
        base = info.get("base") or {}
        if cats:
            parts = []
            for cat in sorted(cats):
                n = int(cats[cat])
                label = skilltree.EDGE_CAT_LABELS.get(cat, cat)
                opened = int(cats_open.get(cat) or 0)
                if opened:
                    parts.append("<span style='color:#FF5C6C'>%s %d（基线 %d）</span>"
                                 % (html_escape(label), opened, int(base.get(cat) or 0)))
                else:
                    parts.append("<span style='color:#7F91AD'>%s %d（已登记例外）</span>"
                                 % (html_escape(label), n))
            tail = "<span style='color:#8EA3C2'>边界命中</span> " + "、".join(parts)
        else:
            tail = "<span style='color:#42D392'>无边界命中</span>"
        return "%s　｜　%s" % (head, tail)

    def _sync_tree_head_card(self):
        """架构视图的标题卡挂在页面标题后；切到其它页或能力包视图时隐藏。"""
        card = getattr(self, "tree_head_card", None)
        if card is None:
            return
        data = getattr(self, "_tree_data", None) or {}
        on_tree = hasattr(self, "stack") and self.stack.currentIndex() == 4
        show = bool(on_tree and self._tree_view() == "arch" and data.get("mode") == "arch")
        if show:
            full_sub = data.get("rootSub") or ""
            leaves = (data.get("counts") or {}).get("leaves")
            layers = (data.get("counts") or {}).get("packages")
            compact = ("%s 层 · %s 个节点" % (layers, leaves)) if leaves else full_sub
            self.tree_head_title.setText(data.get("rootTitle") or "SW Forge 架构分层")
            self.tree_head_sub.setText(compact)
            self.tree_head_sub.setToolTip(full_sub)
            card.setMaximumWidth(420)
            card.adjustSize()
        card.setVisible(show)

    def _apply_tree_view_chrome(self):
        """按视图切换工具栏控件与图例：架构视图没有工具等级与调用频次，就不给这些控件。"""
        arch = self._tree_view() == "arch"
        dev = bool(getattr(self, "_dev_mode", False))
        if hasattr(self, "tree_only_risk"):
            self.tree_only_risk.setVisible(not arch)
            if arch and self.tree_only_risk.isChecked():
                self.tree_only_risk.setChecked(False)
        for name in ("tree_heat_check", "tree_heat_mode", "tree_heat_range"):
            if hasattr(self, name):
                getattr(self, name).setVisible(dev)
        if hasattr(self, "tree_legend_pkg"):
            self.tree_legend_pkg.setVisible(not arch)
        if hasattr(self, "tree_legend_arch"):
            self.tree_legend_arch.setVisible(arch)
        if hasattr(self, "tree_heat_legend"):
            self.tree_heat_legend.setVisible(self._tree_heat_active())
        if hasattr(self, "tree_wide_check"):
            # 架构视图是左侧层链布局（展开详情在右侧，宽度由最宽子树决定），横向铺开只对能力包视图有意义。
            self.tree_wide_check.setEnabled(not arch)
            self.tree_wide_check.setVisible(not arch)
        self._sync_tree_head_card()

    def _on_tree_detail(self, leaf):
        self._tree_current_leaf = leaf
        arch = (self._tree_data or {}).get("mode") == "arch"
        if hasattr(self, "tree_detail_title"):
            if not leaf:
                self.tree_detail_title.setText("架构视图说明" if arch else "能力包视图说明")
            elif arch:
                self.tree_detail_title.setText("节点详情")
            else:
                self.tree_detail_title.setText("技能详情")
        if not leaf:
            if arch:
                cov = (self._tree_data or {}).get("coverage") or {}
                issues = (self._tree_data or {}).get("archIssues") or []
                if issues:
                    tail = ("<br><span style='color:#F0A020'>映射覆盖缺口 %d 项：%s</span>" % (
                        len(issues), html_escape("；".join(issues))))
                else:
                    tail = ("<br><span style='color:#42D392'>映射覆盖门：L0 %d · L1 %d · L4 %d</span>" % (
                        cov.get("l0Others", 0), cov.get("l1Unmapped", 0), cov.get("l4UnknownPkgs", 0)))
                snap = (self._tree_data or {}).get("contractSnapshot") or {}
                if snap.get("mtime"):
                    if snap.get("stale"):
                        tail += ("<br><span style='color:#F0A020'>契约快照落后（%s · %d 个源文件更新），"
                                 "部分语义可能过期</span>" % (snap.get("mtime"), snap.get("newerSources", 0)))
                    else:
                        tail += ("<br><span style='color:#42D392'>契约快照 %s 不落后</span>"
                                 % snap.get("mtime"))
                tail_body = tail[4:] if tail.startswith("<br>") else tail
                self.tree_detail.setText(
                    "<div style='line-height:160%'>"
                    "<span style='color:#8FA3BF'>六层节点</span>　L0 → L1 → SH → L2 → L3 → L4，左侧纵向排列。<br>"
                    "点层展开分组，再点看能力项；点模块 / op 项看跨层出边与边界命中。"
                    "<br><br>" + tail_body + "</div>")
            else:
                mcp = " / ".join((self._tree_data or {}).get("mcpTools") or [])
                suffix = ("<br>MCP 发现入口：" + html_escape(mcp) + "（不计入能力项）") if mcp else ""
                self.tree_detail.setText(
                    "<div style='line-height:160%'>"
                    "<span style='color:#8FA3BF'>层级</span>　能力包 → 用途分组 → 能力项。<br>"
                    "点能力包标题折叠，点能力项看 op、形态、等级与说明。"
                    + suffix + "</div>")
            return
        if arch and leaf.get("kind") in ("com", "module", "segment"):
            kind_label = {"com": "COM 名字", "module": "模块", "segment": "契约段"}.get(leaf.get("kind"), "节点")
            path = str(leaf.get("path") or "")
            badge = ""
            for pkg in (self._tree_data or {}).get("packages") or []:
                if pkg["key"] == leaf.get("package"):
                    badge = pkg["badge"]
                    break
            doc = " ".join((leaf.get("doc") or "").split())
            if len(doc) > 200:
                doc = doc[:199] + "…"
            body = ("　<span style='color:#7F91AD'>%s</span>" % html_escape(path)) if path else ""
            if leaf.get("kind") == "module":
                body += "<br>" + self._arch_edge_html(leaf)
            if self._tree_heat_active():
                body += ("<br><span style='color:#7F91AD'>无调用频次，不参与热力</span>")
            self.tree_detail.setText(
                "<div style='line-height:160%'>"
                "<b style='color:#FFFFFF;font-size:13px'>%s</b>"
                "<span style='color:#8EA3C2'>　类型</span> %s"
                "<span style='color:#8EA3C2'>　规模</span> %s"
                "<span style='color:#8EA3C2'>　%s / %s</span><br>"
                "<span style='color:#B9C8DF'>%s</span>%s</div>" % (
                    html_escape(leaf.get("name", "")), html_escape(kind_label),
                    html_escape(str(leaf.get("tag") or "—")),
                    html_escape(badge), html_escape(leaf.get("branch", "")),
                    html_escape(doc or "—"), body,
                ))
            return
        heat_active = self._tree_heat_active()
        badge = leaf.get("package", "")
        if self._tree_data:
            for pkg in self._tree_data["packages"]:
                if pkg["key"] == leaf.get("package"):
                    badge = pkg["badge"]
                    break
        doc = " ".join((leaf.get("doc") or "").split())
        doc_limit = 100 if heat_active else 130
        if len(doc) > doc_limit:
            doc = doc[:doc_limit - 1] + "…"
        form = "注册工具" if leaf.get("registered") else "op-only"
        slim_html = ""
        if leaf.get("slim"):
            slim_html = ("<span style='color:#FFD166; border:1px solid #FFD166; border-radius:4px;"
                         " padding:0 4px'>　%s %s</span>"
                         % (html_escape(slim_marks.SLIM_SYMBOL), html_escape(slim_marks.SLIM_LABEL)))
        beta_html = ""
        if leaf.get("beta"):
            beta_html = ("<span style='color:#FFB86B; border:1px solid #FF9E3D; border-radius:4px;"
                         " padding:0 4px'>　%s</span>"
                         % html_escape(slim_marks.BETA_LABEL))
        st = skilltree.LEAF_STYLES.get(leaf.get("status"), skilltree.LEAF_STYLES["stable"])
        usage_html = ""
        if heat_active and hasattr(self, "tree_canvas"):
            row = self.tree_canvas.leaf_usage(leaf) or {}
            fail = self.tree_canvas.leaf_failure(leaf) or {}
            count = max(0, int(row.get("count") or 0))
            last = str(row.get("last") or "").strip()
            fail_count = max(0, int(fail.get("count") or 0))
            range_key = self.tree_canvas.heat_range()
            range_label = skilltree.HEAT_RANGE_LABELS.get(range_key, "累计")
            if range_key != "all":
                total_count = self._snapshot_leaf_count("tools", leaf)
                usage_html = ("<span style='color:#FF8FB8'>%s成功 %d 次</span>"
                              "<span style='color:#8EA3C2'>（累计 %d 次）</span>"
                              % (html_escape(range_label), count, total_count))
            else:
                usage_html = "<span style='color:#FF8FB8'>成功 %d 次</span>" % count
            if last:
                usage_html += "<span style='color:#8EA3C2'>（最近 %s）</span>" % html_escape(last)
            if fail_count:
                fail_total = self._snapshot_leaf_count("failures", leaf)
                usage_html += "　<span style='color:#FF7A5C'>失败/拦截 %d 次</span>" % fail_count
                if range_key != "all":
                    usage_html += ("<span style='color:#D7A099'>（累计 %d 次）</span>"
                                   % fail_total)
                code = str(fail.get("code") or "").strip()
                fail_last = str(fail.get("last") or "").strip()
                extra = []
                if code:
                    extra.append(html_escape(code))
                if fail_last:
                    extra.append("最近 " + html_escape(fail_last))
                if extra:
                    usage_html += "<span style='color:#D7A099'>（%s）</span>" % " · ".join(extra)
            else:
                usage_html += "　<span style='color:#7F91AD'>失败/拦截 0 次</span>"
            usage_html += "　"
        self.tree_detail.setText(
            "<div style='line-height:160%'>"
            "<b style='color:#FFFFFF;font-size:13px'>%s</b>"
            "<span style='color:#8EA3C2'>　op</span> <span>%s</span>"
            "<span style='color:#8EA3C2'>　形态</span> %s"
            "<span style='color:#8EA3C2'>　等级</span> <span style='color:%s'>%s</span>"
            "<span style='color:#8EA3C2'>　%s / %s</span>%s%s<br>"
            "%s<span style='color:#B9C8DF'>%s</span>%s</div>" % (
                html_escape(leaf.get("name", "")), html_escape(leaf.get("op", "")),
                html_escape(form), st["dot"], html_escape(leaf.get("level", "")),
                html_escape(badge), html_escape(leaf.get("branch", "")), slim_html, beta_html,
                usage_html, html_escape(doc or "—"),
                ("<br>" + self._arch_edge_html(leaf)) if arch else "",
            ))

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 6, 0)
        cv.setSpacing(12)

        github_card = QFrame()
        github_card.setObjectName("card")
        gh = QVBoxLayout(github_card)
        gh.setContentsMargins(16, 14, 16, 14)
        gh.setSpacing(8)
        gh_head = QHBoxLayout()
        gh_head.addWidget(_section_title("GitHub 身份登录"))
        gh_head.addStretch(1)
        self.github_pill = QLabel("未登录")
        self.github_pill.setObjectName("pill")
        gh_head.addWidget(self.github_pill)
        gh.addLayout(gh_head)
        self.github_account_label = QLabel("尚未登录 GitHub")
        self.github_account_label.setObjectName("mono")
        self.github_account_label.setWordWrap(True)
        self.github_account_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        gh.addWidget(self.github_account_label)
        self.github_client_label = _muted("OAuth Client ID：未配置")
        gh.addWidget(self.github_client_label)
        gh_buttons = QHBoxLayout()
        self.github_login_btn = _button("GitHub 登录", primary=True)
        self.github_login_btn.clicked.connect(self._on_github_login)
        self.github_verify_btn = _button("校验登录", ghost=True)
        self.github_verify_btn.clicked.connect(self._on_github_verify)
        self.github_logout_btn = _button("退出登录", danger=True)
        self.github_logout_btn.clicked.connect(self._on_github_logout)
        self.github_config_btn = _button("配置 Client ID", ghost=True)
        self.github_config_btn.clicked.connect(self._on_github_config_client_id)
        gh_buttons.addWidget(self.github_login_btn)
        gh_buttons.addWidget(self.github_verify_btn)
        gh_buttons.addWidget(self.github_logout_btn)
        gh_buttons.addWidget(self.github_config_btn)
        gh_buttons.addStretch(1)
        gh.addLayout(gh_buttons)
        gh.addWidget(_muted(
            "免费版无需登录；登录后本机加密缓存身份，网络波动不重复登录。"))
        cv.addWidget(github_card)

        dev_card = QFrame()
        dev_card.setObjectName("card")
        dv = QVBoxLayout(dev_card)
        dv.setContentsMargins(16, 14, 16, 14)
        dv.setSpacing(6)
        dv.addWidget(_section_title("开发者模式"))
        self.dev_mode_checkbox = QCheckBox("开启开发者模式")
        self.dev_mode_checkbox.toggled.connect(self._on_dev_mode_toggled)
        dv.addWidget(self.dev_mode_checkbox)
        dv.addWidget(_muted(
            "开启后显示「开发者」页：只读对比本地与云端 origin/main，标记未上传和本地改动。"))
        cv.addWidget(dev_card)

        env_card = QFrame()
        env_card.setObjectName("card")
        ev = QVBoxLayout(env_card)
        ev.setContentsMargins(16, 14, 16, 14)
        ev.setSpacing(10)
        ev.addWidget(_section_title("环境与路径"))
        env_grid = QGridLayout()
        env_grid.setHorizontalSpacing(12)
        env_grid.setVerticalSpacing(7)
        self.env_labels = {}
        keys = [
            ("configPath", "配置文件"), ("home", "SW Forge 程序目录"), ("work", "数据目录"),
            ("skillDir", "技能目录（各宿主）"),
            ("python", "Python"), ("swExe", "SolidWorks"), ("swProgid", "SolidWorks ProgID"), ("port", "桥端口"),
            ("logs", "日志目录"), ("bugs", "Bug 报告目录"), ("bugMailTo", "Bug 报告收件人"),
        ]
        for row, (key, label) in enumerate(keys):
            lbl = QLabel(label)
            lbl.setObjectName("muted")
            val = QLabel("—")
            val.setObjectName("mono")
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            val.setWordWrap(True)
            env_grid.addWidget(lbl, row, 0)
            env_grid.addWidget(val, row, 1)
            env_grid.setColumnStretch(1, 1)
            self.env_labels[key] = val
        ev.addLayout(env_grid)
        erow = QHBoxLayout()
        for text, key in [("打开配置目录", "config"), ("打开工作目录", "work"), ("打开程序目录", "home"), ("打开豆包技能目录", "skill")]:
            btn = _button(text, ghost=True)
            btn.clicked.connect(lambda checked=False, k=key: self.open_env_dir(k))
            erow.addWidget(btn)
        erow.addStretch(1)
        ev.addLayout(erow)
        cv.addWidget(env_card)

        agent_card = QFrame()
        agent_card.setObjectName("card")
        av = QVBoxLayout(agent_card)
        av.setContentsMargins(16, 14, 16, 14)
        av.setSpacing(9)
        ah = QHBoxLayout()
        ah.addWidget(_section_title("Agent 接入（MCP / Skill）"))
        ah.addStretch(1)
        self.skill_pill = QLabel("检测中")
        self.skill_pill.setObjectName("pill")
        ah.addWidget(self.skill_pill)
        av.addLayout(ah)
        self.agent_path_label = QLabel("—")
        self.agent_path_label.setObjectName("mono")
        self.agent_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.agent_path_label.setWordWrap(True)
        av.addWidget(self.agent_path_label)
        self.mcp_text = QPlainTextEdit()
        self.mcp_text.setObjectName("consoleOut")
        self.mcp_text.setReadOnly(True)
        self.mcp_text.setFixedHeight(118)
        av.addWidget(self.mcp_text)
        ab = QHBoxLayout()
        copy_mcp_btn = _button("复制 MCP 配置", primary=True)
        copy_mcp_btn.clicked.connect(self.on_copy_mcp)
        sync_btn = _button("同步技能到全部宿主")
        sync_btn.setToolTip("依次同步到豆包、WorkBuddy 等已登记宿主的技能目录")
        sync_btn.clicked.connect(self.on_sync_skill)
        open_skill_btn = _button("打开占用者技能目录", ghost=True)
        open_skill_btn.setToolTip("打开当前占用 Agent 的技能目录；未占用时回落到豆包目录")
        open_skill_btn.clicked.connect(self._open_agent_skill_dir)
        ab.addWidget(copy_mcp_btn)
        ab.addWidget(sync_btn)
        ab.addWidget(open_skill_btn)
        ab.addStretch(1)
        av.addLayout(ab)
        av.addWidget(_muted("仅管理 MCP / Skill 接入。"))
        cv.addWidget(agent_card)

        update_card = QFrame()
        update_card.setObjectName("card")
        uv = QVBoxLayout(update_card)
        uv.setContentsMargins(16, 14, 16, 14)
        uv.setSpacing(8)
        uv.addWidget(_section_title("版本与更新"))
        self.update_label = QLabel("—")
        self.update_label.setWordWrap(True)
        self.update_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        uv.addWidget(self.update_label)
        ub = QHBoxLayout()
        self.update_check_btn = _button("检查更新", ghost=True)
        self.update_check_btn.clicked.connect(self.on_check_update)
        self.open_releases_btn = _button("打开发布页", ghost=True)
        self.open_releases_btn.clicked.connect(self.on_open_releases)
        open_repo_btn = _button("打开本地仓库目录", ghost=True)
        open_repo_btn.clicked.connect(lambda: self._open_path(str(backend.REPO_ROOT)))
        ub.addWidget(self.update_check_btn)
        ub.addWidget(self.open_releases_btn)
        ub.addWidget(open_repo_btn)
        ub.addStretch(1)
        uv.addLayout(ub)
        uv.addWidget(_muted(
            "更新检查走 GitHub Releases（%s）；下载仓库内容请到「开始」页。"
            % backend.GITHUB_REPO))
        cv.addWidget(update_card)

        about_card = QFrame()
        about_card.setObjectName("card")
        bv = QVBoxLayout(about_card)
        bv.setContentsMargins(16, 14, 16, 14)
        bv.setSpacing(8)
        bv.addWidget(_section_title("关于 ForgeDock"))
        bv.addWidget(_muted(
            "ForgeDock（锻坞）· SW Forge 旁路辅助工具，非建模必选组件。"
            "关闭窗口收起到托盘，右键托盘图标可显示或退出。"))
        bb = QHBoxLayout()
        quit_btn = _button("退出 ForgeDock", danger=True)
        quit_btn.clicked.connect(self.quit_app)
        bb.addWidget(quit_btn)
        bb.addStretch(1)
        bv.addLayout(bb)
        cv.addWidget(about_card)
        cv.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page

    def _build_dev_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 6, 0)
        cv.setSpacing(12)

        cards = QGridLayout()
        cards.setHorizontalSpacing(12)
        cards.setVerticalSpacing(12)
        self.dev_card_local = StatCard("本地实扫", theme.COLORS["accent"])
        self.dev_card_remote = StatCard("云端仓库", theme.COLORS["accent2"])
        self.dev_card_diff = StatCard("未上传 / 待推送", theme.COLORS["err"])
        self.dev_card_git = StatCard("Git 状态", theme.COLORS["purple"])
        cards.addWidget(self.dev_card_local, 0, 0)
        cards.addWidget(self.dev_card_remote, 0, 1)
        cards.addWidget(self.dev_card_diff, 1, 0)
        cards.addWidget(self.dev_card_git, 1, 1)
        cards.setColumnStretch(0, 1)
        cards.setColumnStretch(1, 1)
        cv.addLayout(cards)

        status_card = QFrame()
        status_card.setObjectName("card")
        sv = QVBoxLayout(status_card)
        sv.setContentsMargins(16, 14, 16, 14)
        sv.setSpacing(8)
        sh = QHBoxLayout()
        sh.addWidget(_section_title("扫描与云端同步"))
        sh.addStretch(1)
        self.dev_refresh_btn = _button("刷新本地 + 云端", primary=True,
                                        tip="重新扫描本地工作区，并 git fetch 后扫描云端 origin/main")
        self.dev_refresh_btn.clicked.connect(self._refresh_dev_both)
        sh.addWidget(self.dev_refresh_btn)
        self.dev_copy_btn = _button("复制未上传清单", ghost=True)
        self.dev_copy_btn.clicked.connect(self.copy_dev_unuploaded)
        sh.addWidget(self.dev_copy_btn)
        sv.addLayout(sh)
        self.dev_scan_label = _muted("本地实时扫描：等待开启")
        sv.addWidget(self.dev_scan_label)
        self.dev_remote_label = QLabel("云端仓库：尚未扫描")
        self.dev_remote_label.setObjectName("mono")
        self.dev_remote_label.setWordWrap(True)
        self.dev_remote_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sv.addWidget(self.dev_remote_label)
        sv.addWidget(_muted(
            "只读扫描：本地读 packages/** 与 contract.py，云端经 git fetch 读 origin/main，不修改、不推送。"))
        cv.addWidget(status_card)

        usage_card = QFrame()
        usage_card.setObjectName("card")
        uv = QVBoxLayout(usage_card)
        uv.setContentsMargins(16, 14, 16, 14)
        uv.setSpacing(9)
        uh = QHBoxLayout()
        uh.addWidget(_section_title("工具使用次数"))
        uh.addSpacing(10)
        self.usage_total_label = QLabel("0 次")
        self.usage_total_label.setStyleSheet(
            "font-size: 22px; font-weight: 800; color: %s;" % theme.COLORS["accent"])
        uh.addWidget(self.usage_total_label)
        uh.addStretch(1)
        self.usage_reset_btn = _button(
            "清零", ghost=True, tip="清零累计次数，并从当前日志末尾重新开始统计")
        self.usage_reset_btn.clicked.connect(self._on_reset_usage)
        uh.addWidget(self.usage_reset_btn)
        uv.addLayout(uh)
        self.usage_summary = _muted(
            "成功调用 +1；失败 / 拦截 / 回滚不计。")
        uv.addWidget(self.usage_summary)
        self.usage_discovery_label = _muted(
            "发现类调用：搜索 0 · 说明 0")
        uv.addWidget(self.usage_discovery_label)

        self.usage_table = QTableView()
        self.usage_model = KeyedTableModel(
            ["工具", "暴露类型", "成功次数", "最近成功"], _prepare_usage_table_row, self)
        self.usage_table.setModel(self.usage_model)
        self.usage_table.verticalHeader().setVisible(False)
        self.usage_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.usage_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.usage_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.usage_table.setAlternatingRowColors(True)
        usage_header = self.usage_table.horizontalHeader()
        usage_header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in ((1, 120), (2, 90), (3, 160)):
            usage_header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.usage_table.setColumnWidth(col, width)
        self.usage_table.setMinimumHeight(150)
        self.usage_table.setMaximumHeight(230)
        uv.addWidget(self.usage_table)
        self.usage_hint = _muted("暂无成功记录。")
        uv.addWidget(self.usage_hint)
        cv.addWidget(usage_card)

        fail_card = QFrame()
        fail_card.setObjectName("card")
        fv = QVBoxLayout(fail_card)
        fv.setContentsMargins(16, 14, 16, 14)
        fv.setSpacing(9)
        fh = QHBoxLayout()
        fh.addWidget(_section_title("失败 / 拦截统计"))
        fh.addSpacing(10)
        self.fail_total_label = QLabel("0 次")
        self.fail_total_label.setStyleSheet(
            "font-size: 22px; font-weight: 800; color: %s;" % theme.COLORS["warn"])
        fh.addWidget(self.fail_total_label)
        fh.addStretch(1)
        fv.addLayout(fh)
        self.fail_codes_label = _muted("错误码分布：暂无失败/拦截记录。")
        fv.addWidget(self.fail_codes_label)

        self.dev_fail_table = QTableView()
        self.dev_fail_model = KeyedTableModel(
            ["工具", "失败/拦截", "最近错误码", "最近失败", "最近说明"],
            _prepare_dev_fail_table_row, self)
        self.dev_fail_table.setModel(self.dev_fail_model)
        self.dev_fail_table.verticalHeader().setVisible(False)
        self.dev_fail_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.dev_fail_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.dev_fail_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.dev_fail_table.setAlternatingRowColors(True)
        fail_header = self.dev_fail_table.horizontalHeader()
        for col, width in ((0, 110), (1, 90), (2, 110), (3, 150)):
            fail_header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.dev_fail_table.setColumnWidth(col, width)
        fail_header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.dev_fail_table.setMinimumHeight(130)
        self.dev_fail_table.setMaximumHeight(220)
        fv.addWidget(self.dev_fail_table)
        self.fail_hint = _muted(
            "暂无失败 / 拦截记录。")
        fv.addWidget(self.fail_hint)
        cv.addWidget(fail_card)

        list_card = QFrame()
        list_card.setObjectName("card")
        lv = QVBoxLayout(list_card)
        lv.setContentsMargins(16, 14, 16, 14)
        lv.setSpacing(9)
        lh = QHBoxLayout()
        lh.addWidget(_section_title("本地工具 / op 明细"))
        lh.addStretch(1)
        filter_lbl = QLabel("筛选")
        filter_lbl.setObjectName("muted")
        lh.addWidget(filter_lbl)
        self.dev_filter = QComboBox()
        self.dev_filter.addItem("待处理（未上传 + 有本地改动）", "pending")
        self.dev_filter.addItem("仅未上传", "unuploaded")
        self.dev_filter.addItem("有本地改动", "uploaded_dirty")
        self.dev_filter.addItem("全部本地项", "all")
        self.dev_filter.addItem("已上传", "uploaded")
        self.dev_filter.addItem("云端独有", "remote_only")
        self.dev_filter.setMinimumWidth(220)
        lh.addWidget(self.dev_filter)
        lv.addLayout(lh)

        self.dev_table = QTableWidget(0, 5)
        self.dev_table.setHorizontalHeaderLabels(["状态", "名称", "类型", "能力包", "文件"])
        self.dev_table.verticalHeader().setVisible(False)
        self.dev_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.dev_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.dev_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.dev_table.setAlternatingRowColors(True)
        header = self.dev_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.dev_table.setMinimumHeight(280)
        lv.addWidget(self.dev_table, 1)
        self.dev_table_hint = _muted("开启开发者模式后自动扫描。")
        lv.addWidget(self.dev_table_hint)
        self.dev_filter.currentIndexChanged.connect(self._render_dev_table)
        cv.addWidget(list_card, 1)
        cv.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page

    def _build_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            return
        self.tray = QSystemTrayIcon(QIcon(str(ICON_PATH)) if ICON_PATH.is_file() else QIcon(), self)
        self.tray.setToolTip("ForgeDock · 锻坞")
        menu = QMenu()
        show_action = QAction("显示 ForgeDock", self)
        show_action.triggered.connect(self.show_from_tray)
        bug_action = QAction("生成 Bug 报告", self)
        bug_action.triggered.connect(self.show_bug_from_tray)
        log_action = QAction("查看日志与告警", self)
        log_action.triggered.connect(self.show_logs_from_tray)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(show_action)
        menu.addAction(log_action)
        menu.addAction(bug_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray_activated)
        self.tray.show()

    # ---------------------------------------------------------------- threading
    def run_async(self, fn, on_done=None, on_error=None, on_finished=None):
        worker = Worker(fn)
        if on_done:
            worker.signals.done.connect(on_done)
        worker.signals.error.connect(on_error or self._on_async_error)
        worker.signals.finished.connect(lambda w=worker: self._workers.discard(w))
        if on_finished:
            worker.signals.finished.connect(on_finished)
        self._workers.add(worker)
        self.pool.start(worker)

    def _on_async_error(self, message: str):
        self.statusBar().showMessage("操作失败：%s" % message[:160])
        QMessageBox.warning(self, "ForgeDock", message)

    # ---------------------------------------------------------------- page nav
    def switch_page(self, index: int):
        total = len(PAGE_META) + 1
        if not 0 <= index < total:
            return
        if index == len(PAGE_META) and not self._dev_mode:
            return
        meta = PAGE_META[index] if index < len(PAGE_META) else DEV_PAGE_META
        if index != 4 and hasattr(self, "_tree_timer"):
            self._tree_timer.stop()
            self._tree_pending_at = None
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        self.page_title.setText(meta[0])
        self.page_sub.setText(meta[1])
        self._sync_tree_head_card()
        if index == 1:
            self.refresh_bug_history()
        elif index == 2:
            self._mark_alerts_read()
            self._render_log_table(force=True)
            self._render_action_stream(force=True)
            self._schedule_action_rebuild(0)
        elif index == 0:
            self._render_overview_logs(force=True)
        elif index == 3:
            self._render_agent_state(self._last_agent_snapshot)
            self._on_agent_refresh()
        elif index == 4:
            self._on_tree_page_shown()
        elif index == 5:
            self._refresh_settings_view(backend.settings())
        elif index == len(PAGE_META):
            self._on_dev_page_shown()

    def show_from_tray(self):
        self._really_quit = False
        self.showNormal()
        self.raise_()
        self.activateWindow()
        try:
            import ctypes
            hwnd = int(self.winId())
            ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:  # noqa: BLE001
            pass

    def show_bug_from_tray(self):
        self.show_from_tray()
        self.switch_page(1)

    def show_logs_from_tray(self):
        self.show_from_tray()
        self.switch_page(2)

    def on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.show_from_tray()

    def closeEvent(self, event):
        if self.tray and not self._really_quit:
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage("ForgeDock", "已收起到托盘，右键托盘图标可重新显示或退出。",
                                      QSystemTrayIcon.Information, 2500)
            return
        self._stop_tree_web()
        event.accept()
        if not self.tray:
            QApplication.instance().quit()

    def _tick_dock_life(self):
        try:
            self._dock_life.heartbeat(
                log_summary=True,
                bridge_online=self._bridge_online,
                sw_running=self._sw_running,
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_dock_about_to_quit(self):
        try:
            if hasattr(self, "_life_timer"):
                self._life_timer.stop()
            if hasattr(self, "_sysmon_timer"):
                self._sysmon_timer.stop()
            self._dock_life.stop("正常退出")
        except Exception:  # noqa: BLE001
            pass

    def quit_app(self):
        self._really_quit = True
        try:
            if hasattr(self, "_life_timer"):
                self._life_timer.stop()
            if hasattr(self, "_sysmon_timer"):
                self._sysmon_timer.stop()
            self._dock_life.stop("用户退出")
        except Exception:  # noqa: BLE001
            pass
        self._stop_tree_web()
        if self.tray:
            self.tray.hide()
        QApplication.instance().quit()

    # ---------------------------------------------------------------- state polling
    def _collect_state(self, include_agents: bool = True):
        client = backend.BridgeClient()
        health = client.health(timeout=0.35)
        return {
            "health": health,
            "port": client.port,
            "sw": backend.solidworks_running(),
            "fails": backend.recent_failures(12),
            "settings": backend.settings(),
            "agents": backend.agent_snapshot() if include_agents else None,
        }

    def refresh_all(self):
        if self._polling:
            return
        self._polling = True
        self.refresh_btn.setEnabled(False)
        now = time.monotonic()
        include_agents = (self.stack.currentIndex() in (0, 3)
                          or (now - getattr(self, "_last_agent_scan", 0.0)) >= 15.0)
        if include_agents:
            self._last_agent_scan = now
        self.run_async(lambda: self._collect_state(include_agents),
                       self._apply_state, self._on_poll_error, self._end_poll)

    def _end_poll(self):
        self._polling = False
        self.refresh_btn.setEnabled(True)

    def _on_poll_error(self, message: str):
        self.statusBar().showMessage("刷新失败：%s" % message[:160])

    def _refresh_soon(self, ms: int = 600):
        QTimer.singleShot(ms, self.refresh_all)

    def on_manual_refresh(self):
        self.refresh_all()
        if self.stack.currentIndex() == 2:
            self.refresh_feature_tree(manual=True)
        if self.stack.currentIndex() == 4:
            self._reload_tree_data(force=True)
        if self._dev_mode:
            self._refresh_dev_both()

    # ---------------------------------------------------------------- GitHub auth
    def _github_session_path(self) -> Path:
        return self._ui_state_path().with_name("forge-dock-github.json")

    def _github_client_id(self) -> str:
        env = os.environ.get("SW_FORGE_GITHUB_CLIENT_ID", "").strip()
        if env:
            return env
        saved = str(getattr(self, "_github_client_id_saved", "") or "").strip()
        if saved:
            return saved
        return str((self._settings_cache or {}).get("githubClientId") or "").strip()

    def _render_github_auth_card(self):
        if not hasattr(self, "github_pill"):
            return
        session = self._github_session or {}
        user = session.get("user") or {}
        logged_in = bool(user.get("login"))
        client_id = self._github_client_id()
        busy = bool(self._github_busy)
        if logged_in:
            self.github_pill.setText("已登录")
            self.github_pill.setStyleSheet(
                "background: %s; color: #0B1220;" % theme.COLORS["ok"])
            name = (" (%s)" % user.get("name")) if user.get("name") else ""
            lines = ["GitHub：@%s%s" % (user.get("login"), name),
                     "用户 ID：%s" % (user.get("id") or "—")]
            if session.get("scopes"):
                lines.append("授权范围：%s" % session.get("scopes"))
            if session.get("error"):
                lines.append("提示：%s" % session.get("error"))
            self.github_account_label.setText("\n".join(lines))
        else:
            self.github_pill.setText("未登录")
            self.github_pill.setStyleSheet(
                "background: %s; color: #0B1220;" % theme.COLORS["warn"])
            self.github_account_label.setText("尚未登录 GitHub")
        if client_id:
            masked = (client_id[:6] + "…" + client_id[-4:]) if len(client_id) > 12 else client_id
            self.github_client_label.setText("OAuth Client ID：已配置（%s）" % masked)
        else:
            self.github_client_label.setText("OAuth Client ID：未配置（点“配置 Client ID”填写）")
        self.github_login_btn.setText("重新登录" if logged_in else "GitHub 登录")
        self.github_login_btn.setEnabled(not busy)
        self.github_verify_btn.setVisible(logged_in)
        self.github_verify_btn.setEnabled(logged_in and bool(session.get("hasToken")) and not busy)
        if logged_in and not session.get("hasToken"):
            self.github_verify_btn.setToolTip("本机没有可用令牌，请点击“重新登录”")
        else:
            self.github_verify_btn.setToolTip("联网向 GitHub 校验当前登录；网络失败时保留本地缓存")
        self.github_logout_btn.setVisible(logged_in)
        self.github_logout_btn.setEnabled(logged_in and not busy)
        self.github_config_btn.setText("修改 Client ID" if client_id else "配置 Client ID")
        self.github_config_btn.setEnabled(not busy)

    def _show_github_client_help(self):
        box = QMessageBox(self)
        box.setWindowTitle("需要 GitHub OAuth Client ID")
        box.setIcon(QMessageBox.Information)
        box.setText("还没有配置 GitHub OAuth App 的 Client ID。")
        box.setInformativeText(
            "注册步骤：\n"
            "1. 打开 GitHub Settings → Developer settings → OAuth Apps → New OAuth App\n"
            "2. Application name 填 ForgeDock；Homepage URL 可填项目仓库地址\n"
            "3. Authorization callback URL 填 http://127.0.0.1/\n"
            "4. 勾选 Enable Device Flow，创建后复制 Client ID\n"
            "5. 回到 ForgeDock 点“配置 Client ID”粘贴（Client ID 是公开信息，不是密码）")
        open_btn = box.addButton("打开创建页面", QMessageBox.ActionRole)
        box.addButton("知道了", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl("https://github.com/settings/applications/new"))

    def _on_github_config_client_id(self):
        current = self._github_client_id()
        text, ok = QInputDialog.getText(
            self, "GitHub OAuth Client ID",
            "粘贴 GitHub OAuth App 的 Client ID（公开信息，不是密码）：",
            QLineEdit.Normal, current)
        if not ok:
            return
        value = text.strip()
        if value and not re.fullmatch(r"[A-Za-z0-9_.-]{10,120}", value):
            QMessageBox.warning(self, "GitHub OAuth Client ID", "Client ID 格式看起来不正确，请粘贴 GitHub 提供的完整 Client ID。")
            return
        self._github_client_id_saved = value
        self._save_ui_state()
        self._render_github_auth_card()
        self.statusBar().showMessage("GitHub Client ID 已保存" if value else "已清除本地 GitHub Client ID")

    def _on_github_login(self):
        if self._github_busy:
            return
        client_id = self._github_client_id()
        if not client_id:
            self._show_github_client_help()
            return
        if self._github_login_dialog is not None and self._github_login_dialog.isVisible():
            self._github_login_dialog.raise_()
            self._github_login_dialog.activateWindow()
            return
        dlg = GitHubDeviceLoginDialog(self, client_id, self._on_github_login_success)
        self._github_login_dialog = dlg
        dlg.finished.connect(lambda _result, d=dlg: self._clear_github_dialog(d))
        dlg.show()

    def _clear_github_dialog(self, dialog):
        if self._github_login_dialog is dialog:
            self._github_login_dialog = None
        self._render_github_auth_card()

    def _on_github_login_success(self, token: str, user: dict, scopes: str):
        session = github_auth.save_session(
            self._github_session_path(), token, user, scopes or github_auth.DEFAULT_SCOPE)
        self._github_session = session
        self._render_github_auth_card()
        login = (user or {}).get("login") or "GitHub 用户"
        if session.get("error"):
            QMessageBox.warning(self, "GitHub 登录", str(session.get("error")))
        self.statusBar().showMessage("GitHub 已登录：@%s" % login)

    def _on_github_verify(self):
        if self._github_busy:
            return
        session = self._github_session or {}
        token = str(session.get("token") or "")
        if not token:
            QMessageBox.information(self, "GitHub 登录", "本机没有可用的 GitHub 令牌，请点击“重新登录”重新授权。")
            return
        self._github_busy = True
        self._render_github_auth_card()
        self.statusBar().showMessage("正在向 GitHub 校验登录状态…")

        def work():
            try:
                return {"ok": True, "user": github_auth.fetch_user(token)}
            except github_auth.GitHubAuthError as exc:
                return {"ok": False, "code": exc.code, "message": str(exc)}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "code": "error", "message": "%s: %s" % (type(exc).__name__, exc)}

        def done(result):
            self._github_busy = False
            result = result if isinstance(result, dict) else {"ok": False, "message": "校验返回为空"}
            if result.get("ok"):
                try:
                    self._github_session = github_auth.save_session(
                        self._github_session_path(), token, result.get("user") or {},
                        session.get("scopes") or github_auth.DEFAULT_SCOPE)
                    self.statusBar().showMessage(
                        "GitHub 身份校验通过：@%s" % ((result.get("user") or {}).get("login") or ""))
                except Exception as exc:  # noqa: BLE001
                    self.statusBar().showMessage("GitHub 校验通过，但本地缓存写入失败：%s" % str(exc)[:120])
            elif result.get("code") == "unauthorized":
                # 令牌失效/被撤销时保留已缓存的 GitHub 身份，不清空登录状态，避免用户感觉“掉线”。
                self._github_session = github_auth.save_session(
                    self._github_session_path(), "", session.get("user") or {},
                    session.get("scopes") or github_auth.DEFAULT_SCOPE,
                    session.get("loggedInAt") or None)
                self._github_session["error"] = "GitHub 令牌已失效或被撤销，请点击“重新登录”重新授权。"
                QMessageBox.information(self, "GitHub 登录", self._github_session["error"])
            else:
                self.statusBar().showMessage(
                    "GitHub 暂时无法校验，继续使用本地缓存身份：%s" % str(result.get("message") or "")[:140])
            self._render_github_auth_card()

        def failed(message):
            self._github_busy = False
            self._render_github_auth_card()
            self.statusBar().showMessage("GitHub 校验失败（保留本地缓存）：%s" % str(message)[:140])

        self.run_async(work, done, failed)

    def _on_github_logout(self):
        answer = QMessageBox.question(
            self, "退出 GitHub 登录",
            "将删除本机缓存的 GitHub 登录信息，确定退出吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        github_auth.clear_session(self._github_session_path())
        self._github_session = github_auth.load_session(self._github_session_path())
        self._render_github_auth_card()
        self.statusBar().showMessage("已退出 GitHub 登录")

    # ---------------------------------------------------------------- developer mode
    def _ui_state_path(self) -> Path:
        work = str(self._settings_cache.get("work") or "").strip()
        base = (Path(os.path.expandvars(os.path.expanduser(work))) if work
                else Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "sw-forge")
        return base / "forge-dock-ui.json"

    def _load_ui_state(self):
        try:
            path = self._ui_state_path()
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._dev_mode = bool(raw.get("devMode"))
                    self._github_client_id_saved = str(raw.get("githubClientId") or "").strip()
                    self._download_path = str(raw.get("downloadPath") or "").strip()
        except Exception:  # noqa: BLE001
            self._dev_mode = False
            self._github_client_id_saved = ""
            self._download_path = ""

    def _save_ui_state(self):
        try:
            path = self._ui_state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "devMode": bool(self._dev_mode)}
            if getattr(self, "_github_client_id_saved", ""):
                payload["githubClientId"] = str(self._github_client_id_saved).strip()
            if getattr(self, "_download_path", ""):
                payload["downloadPath"] = str(self._download_path).strip()
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            pass

    def _apply_dev_mode_visibility(self):
        if hasattr(self, "dev_nav_btn"):
            self.dev_nav_btn.setVisible(bool(self._dev_mode))
        if hasattr(self, "dev_mode_checkbox"):
            self.dev_mode_checkbox.blockSignals(True)
            self.dev_mode_checkbox.setChecked(bool(self._dev_mode))
            self.dev_mode_checkbox.blockSignals(False)
        if hasattr(self, "dev_scan_label") and not self._dev_mode:
            self.dev_scan_label.setText("本地实时扫描：未开启（在设置页勾选开发者模式）")
        if hasattr(self, "tree_heat_check"):
            self.tree_heat_check.blockSignals(True)
            if not self._dev_mode:
                self.tree_heat_check.setChecked(False)
            self.tree_heat_check.blockSignals(False)
            self.tree_heat_check.setVisible(bool(self._dev_mode))
        if hasattr(self, "tree_heat_mode"):
            self.tree_heat_mode.setVisible(bool(self._dev_mode))
            self.tree_heat_mode.setEnabled(bool(self.tree_heat_check.isChecked()))
        if hasattr(self, "tree_heat_range"):
            self.tree_heat_range.setVisible(bool(self._dev_mode))
            self.tree_heat_range.setEnabled(bool(self.tree_heat_check.isChecked()))
        self._apply_tree_view_chrome()
        self._sync_tree_usage()
        if hasattr(self, "tree_detail"):
            self._on_tree_detail(getattr(self, "_tree_current_leaf", None))
        self._sync_sysmon_feature()

    def _sync_sysmon_feature(self):
        """开发者模式专属：懒加 12 小时资源页并启停采样；关闭时不显示、不采样、不附带设备状态。"""
        if not hasattr(self, "log_tabs") or not hasattr(self, "_sysmon"):
            return
        if self._dev_mode:
            self._ensure_sysmon_tab()
            self._monitor.set_device_provider(self._sysmon.snapshot)
            if not self._sysmon_loaded:
                self._sysmon.load()
                self._sysmon_loaded = True
            if hasattr(self, "_sysmon_timer") and not self._sysmon_timer.isActive():
                self._sysmon_timer.start()
            self._tick_sysmon()
        else:
            self._monitor.set_device_provider(None)
            if hasattr(self, "_sysmon_timer"):
                self._sysmon_timer.stop()
            if self._sysmon_tab is not None and hasattr(self, "log_tabs"):
                idx = self.log_tabs.indexOf(self._sysmon_tab)
                if idx >= 0:
                    if self.log_tabs.currentIndex() == idx:
                        self.log_tabs.setCurrentIndex(0)
                    self.log_tabs.removeTab(idx)

    def _ensure_sysmon_tab(self):
        if not hasattr(self, "log_tabs"):
            return
        if self._sysmon_tab is None:
            self._sysmon_tab = self._build_sysmon_tab()
        if self.log_tabs.indexOf(self._sysmon_tab) < 0:
            idx = self.log_tabs.addTab(self._sysmon_tab, "12 小时资源")
            self.log_tabs.setTabToolTip(
                idx, "开发者模式：最近 12 小时 SolidWorks 内存 / CPU 与整机资源采样")

    def _build_sysmon_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(_muted(
            "开发者模式专属 · 只读采样 SolidWorks 进程与整机资源，保留最近 12 小时；"
            "关闭开发者模式后不显示、不采样，也不在日志事件里附加设备状态。"))

        card = QFrame()
        card.setObjectName("card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 12, 16, 14)
        cv.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(_section_title("SolidWorks 内存 / CPU · 12 小时"))
        head.addStretch(1)
        self._sysmon_status_label = _muted("等待采样…")
        head.addWidget(self._sysmon_status_label)
        cv.addLayout(head)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        export_btn = _button("导出 CSV", primary=True)
        export_btn.clicked.connect(self._export_sysmon_csv)
        controls.addWidget(export_btn)
        clear_btn = _button("清空记录", ghost=True)
        clear_btn.clicked.connect(self._clear_sysmon_records)
        controls.addWidget(clear_btn)
        controls.addStretch(1)
        controls.addWidget(_muted("每 2 秒采样一次 · 窗口滚动保留 12 小时"))
        cv.addLayout(controls)

        self._sysmon_summary_label = QLabel("等待采样…")
        self._sysmon_summary_label.setWordWrap(True)
        self._sysmon_summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._sysmon_summary_label.setStyleSheet("color: #DCE8FA; font-size: 12px;")
        cv.addWidget(self._sysmon_summary_label)

        self._sysmon_chart = SysResourceChart()
        cv.addWidget(self._sysmon_chart, 1)
        layout.addWidget(card, 1)
        return tab

    def _tick_sysmon(self):
        if not self._dev_mode or not hasattr(self, "_sysmon"):
            return
        try:
            self._sysmon.sample()
        except Exception as exc:  # noqa: BLE001
            self.statusBar().showMessage("资源采样失败：%s" % str(exc)[:120])
        self._update_sysmon_ui()

    def _update_sysmon_ui(self):
        if self._sysmon_chart is None or self._sysmon_summary_label is None:
            return
        rows = self._sysmon.history()
        summary = self._sysmon.summary()
        self._sysmon_chart.set_samples(rows)
        cur = summary.get("current") or {}
        cur_text = sysmonitor.format_device_summary(cur) if cur else "等待采样…"
        lines = ["当前：" + cur_text]
        if summary.get("runningCount"):
            def _num(val, unit="", fmt="%.1f"):
                return (fmt % float(val) + unit) if isinstance(val, (int, float)) else "—"
            peak_bits = [
                "私有内存峰值 %s（%s）" % (
                    _num(summary.get("peakPrivateMB"), " MB"), summary.get("peakPrivateAt") or "—"),
                "工作集峰值 %s（%s）" % (
                    _num(summary.get("peakMemMB"), " MB"), summary.get("peakMemAt") or "—"),
                "CPU 峰值 %s（%s）" % (
                    _num(summary.get("peakCpuPct"), "%"), summary.get("peakCpuAt") or "—"),
                "平均 CPU %s" % _num(summary.get("avgCpuPct"), "%"),
            ]
            lines.append("12 小时峰值：" + " · ".join(peak_bits))
        else:
            lines.append("12 小时峰值：窗口内 SolidWorks 均未运行")
        lines.append(
            "采样窗口：%s ~ %s · 共 %d 条（SW 运行 %d 条）" % (
                summary.get("windowStart") or "—", summary.get("windowEnd") or "—",
                int(summary.get("count") or 0), int(summary.get("runningCount") or 0)))
        self._sysmon_summary_label.setText("\n".join(lines))
        if self._sysmon_status_label is not None:
            err = self._sysmon.last_error
            self._sysmon_status_label.setText(
                ("采样中 · 错误：%s" % err[:80]) if err else "采样中 · 每 2 秒")
            self._sysmon_status_label.setToolTip(err)

    def _export_sysmon_csv(self):
        if not hasattr(self, "_sysmon"):
            return
        default_name = "sysmon-%s.csv" % time.strftime("%Y%m%d-%H%M%S")
        base_dir = Path(self._usage_logs_dir or str(self._ui_state_path().parent / "logs"))
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出 12 小时资源 CSV", str(base_dir / default_name), "CSV (*.csv)")
        if not path:
            return
        try:
            out = self._sysmon.export_csv(path)
            self.statusBar().showMessage("已导出资源监测 CSV：%s" % out)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", "%s: %s" % (type(exc).__name__, exc))

    def _clear_sysmon_records(self):
        if not hasattr(self, "_sysmon"):
            return
        ans = QMessageBox.question(
            self, "清空资源记录", "确定清空最近 12 小时的 SolidWorks 内存 / CPU 采样记录吗？")
        if ans != QMessageBox.Yes:
            return
        self._sysmon.clear()
        self._update_sysmon_ui()
        self.statusBar().showMessage("已清空 12 小时资源采样记录")

    def _on_dev_mode_toggled(self, checked):
        enabled = bool(checked)
        if self._dev_mode == enabled:
            return
        self._dev_mode = enabled
        self._save_ui_state()
        self._apply_dev_mode_visibility()
        if enabled:
            self.statusBar().showMessage("开发者模式已开启，正在扫描本地与云端工具…")
            self._start_dev_scans()
        else:
            self._dev_timer.stop()
            self._dev_remote_timer.stop()
            self._usage_timer.stop()
            self._dev_pending_at = None
            if self.stack.currentIndex() == len(PAGE_META):
                self.switch_page(len(PAGE_META) - 1)
            self.statusBar().showMessage("开发者模式已关闭")

    def _start_dev_scans(self):
        if not self._dev_mode:
            return
        if hasattr(self, "_dev_timer") and not self._dev_timer.isActive():
            self._dev_timer.start()
        if hasattr(self, "_dev_remote_timer") and not self._dev_remote_timer.isActive():
            self._dev_remote_timer.start()
        if hasattr(self, "_usage_timer") and not self._usage_timer.isActive():
            self._usage_timer.start()
        self._dev_last_sig = None
        self._dev_pending_at = None
        self._poll_usage_stats()
        self._scan_dev_local()
        self._refresh_dev_remote()

    def _on_dev_page_shown(self):
        if not self._dev_mode:
            return
        self._render_usage_card()
        self._poll_usage_stats()
        self._render_dev_page()
        if self._dev_local is None and not self._dev_scanning_local:
            self._scan_dev_local()
        if not self._dev_scanning_remote:
            self._refresh_dev_remote()

    def _poll_usage_stats(self):
        """开发者模式增量读取 run-*.jsonl 与 discovery MCP 日志，仅在技能树/开发者页活跃。"""
        if not self._dev_mode or not hasattr(self, "_usage_counter"):
            return
        if self.stack.currentIndex() not in (4, len(PAGE_META)):
            return
        logs_dir = str(self._settings_cache.get("logs") or "")
        if logs_dir != self._usage_logs_dir:
            self._usage_logs_dir = logs_dir
            self._usage_counter.set_logs_dir(logs_dir)
            self._usage_poll_gen += 1
        if self._usage_polling:
            return
        self._usage_polling = True
        gen = self._usage_poll_gen

        def done(snapshot):
            self._usage_polling = False
            if gen != self._usage_poll_gen:
                return
            if snapshot != self._usage_snapshot:
                self._usage_snapshot = snapshot
                self._render_usage_card()

        def failed(_msg):
            self._usage_polling = False

        self.run_async(self._usage_counter.poll, done, failed)

    def _render_usage_card(self):
        if not hasattr(self, "usage_total_label"):
            return
        snap = self._usage_snapshot or {}
        total = int(snap.get("total") or 0)
        rows = list(snap.get("tools") or [])
        disc_rows = {row.get("name"): row for row in (snap.get("discovery") or [])
                     if isinstance(row, dict)}
        search_row = disc_rows.get("sw_search_tools") or {}
        describe_row = disc_rows.get("sw_describe_tool") or {}
        self.usage_total_label.setText("%d 次" % total)
        started = str(snap.get("startedAt") or "").strip() or "尚未开始"
        failed_since = str(snap.get("failureStartedAt") or "").strip() or started
        self.usage_summary.setText(
            "成功调用 +1；失败 / 拦截 / 回滚不计。起点：%s" % started)
        self.usage_discovery_label.setText(
            "发现类调用：搜索 %d · 说明 %d"
            % (int(search_row.get("count") or 0), int(describe_row.get("count") or 0)))
        tip_lines = ["发现类调用来自 forge_mcp.log 的成功返回，不混入工具总次数。"]
        for name, row in (("sw_search_tools", search_row), ("sw_describe_tool", describe_row)):
            last = str(row.get("last") or "").strip()
            if last:
                tip_lines.append("%s 最近成功：%s" % (name, last))
        self.usage_discovery_label.setToolTip("\n".join(tip_lines))

        self.usage_model.set_rows(rows)
        if total:
            self.usage_hint.setText(
                "%d 个工具有成功调用 · 按次数排序" % len(rows))
        else:
            self.usage_hint.setText("暂无成功记录。")
        if hasattr(self, "dev_fail_model"):
            self._render_failure_card(snap, failed_since)
        if hasattr(self, "tree_canvas"):
            self._sync_tree_usage()
            if getattr(self, "_tree_current_leaf", None) is not None:
                self._on_tree_detail(self._tree_current_leaf)

    def _render_failure_card(self, snap, failed_since):
        fail_total = int(snap.get("failTotal") or 0)
        fail_rows = list(snap.get("failures") or [])
        code_rows = list(snap.get("errorCodes") or [])
        self.fail_total_label.setText("%d 次" % fail_total)
        if code_rows:
            chips = ["%s %d 次" % (str(row.get("code") or "UNKNOWN"),
                                 int(row.get("count") or 0))
                     for row in code_rows[:8]]
            if len(code_rows) > 8:
                chips.append("…共 %d 种" % len(code_rows))
            self.fail_codes_label.setText("错误码分布：" + " · ".join(chips))
        else:
            self.fail_codes_label.setText("错误码分布：暂无失败/拦截记录。")
        self.dev_fail_model.set_rows(fail_rows)
        if fail_total:
            self.fail_hint.setText(
                "%d 个工具失败 / 拦截 · 按次数排序 · 起点：%s"
                % (len(fail_rows), failed_since))
        else:
            self.fail_hint.setText("暂无失败 / 拦截记录（起点：%s）" % failed_since)

    def _on_reset_usage(self):
        answer = QMessageBox.question(
            self, "清零工具使用次数",
            "将把累计成功次数、各工具计数、失败/拦截统计和发现类调用计数清零，并从当前日志末尾重新开始统计。确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self._usage_poll_gen += 1
        self._usage_snapshot = self._usage_counter.reset()
        self._render_usage_card()
        self.statusBar().showMessage("工具使用次数已清零，后续成功调用重新计数")

    def _poll_dev_changes(self):
        if not self._dev_mode or self.stack.currentIndex() != len(PAGE_META):
            return
        if self._dev_scanning_local or self._dev_sig_scanning:
            return
        self._dev_sig_scanning = True

        def work():
            return devscan.local_signature(backend.REPO_ROOT)

        def done(sig):
            self._dev_sig_scanning = False
            if not self._dev_mode:
                return
            now = time.monotonic()
            if self._dev_last_sig is None:
                self._dev_last_sig = sig
                return
            if sig != self._dev_last_sig:
                self._dev_last_sig = sig
                self._dev_pending_at = now
            if self._dev_pending_at is not None and now - self._dev_pending_at >= 0.35:
                self._dev_pending_at = None
                self._scan_dev_local()

        def failed(_msg):
            self._dev_sig_scanning = False

        self.run_async(work, done, failed)

    def _poll_dev_remote(self):
        if not self._dev_mode or self._dev_scanning_remote:
            return
        if self.stack.currentIndex() != len(PAGE_META):
            return
        self._refresh_dev_remote()

    def _scan_dev_local(self):
        if not self._dev_mode or self._dev_scanning_local:
            return
        self._dev_scanning_local = True
        if hasattr(self, "dev_scan_label"):
            self.dev_scan_label.setText("本地实时扫描：扫描中…")

        def work():
            return devscan.scan_local(backend.REPO_ROOT)

        def done(result):
            self._dev_scanning_local = False
            if not self._dev_mode:
                return
            if isinstance(result, dict) and result.get("ok"):
                self._dev_local = result
                self._recompute_dev_compare()
                self._render_dev_page()
                c = result.get("counts") or {}
                self.statusBar().showMessage("本地工具扫描完成：%s 工具 / %s op" % (c.get("tools", 0), c.get("ops", 0)))
            else:
                err = str((result or {}).get("error") or "本地扫描失败")
                if hasattr(self, "dev_scan_label"):
                    self.dev_scan_label.setText("本地实时扫描：失败 - " + err[:160])

        def failed(msg):
            self._dev_scanning_local = False
            if self._dev_mode and hasattr(self, "dev_scan_label"):
                self.dev_scan_label.setText("本地实时扫描：失败 - " + str(msg)[:160])

        self.run_async(work, done, failed)

    def _refresh_dev_both(self):
        if not self._dev_mode:
            return
        self._scan_dev_local()
        self._refresh_dev_remote()

    def _refresh_dev_remote(self):
        if not self._dev_mode or self._dev_scanning_remote:
            return
        self._dev_scanning_remote = True
        if hasattr(self, "dev_refresh_btn"):
            self.dev_refresh_btn.setEnabled(False)
        if hasattr(self, "dev_remote_label"):
            self.dev_remote_label.setText("云端仓库：正在 git fetch 并扫描 origin/main …")
        self.statusBar().showMessage("开发者模式：正在同步云端仓库并扫描…")

        def work():
            return devscan.scan_remote(backend.REPO_ROOT, fetch=True)

        def done(result):
            self._dev_scanning_remote = False
            if hasattr(self, "dev_refresh_btn"):
                self.dev_refresh_btn.setEnabled(True)
            if not self._dev_mode:
                return
            self._dev_remote = result if isinstance(result, dict) else {"ok": False, "error": "云端扫描返回为空"}
            self._recompute_dev_compare()
            self._render_dev_page()
            if self._dev_remote.get("ok"):
                self.statusBar().showMessage("云端仓库扫描完成：%s" % self._dev_remote.get("shortCommit", ""))
            else:
                msg = str(self._dev_remote.get("error") or self._dev_remote.get("fetchError") or "未知错误")
                self.statusBar().showMessage("云端仓库扫描失败：" + msg[:140])

        def failed(msg):
            self._dev_scanning_remote = False
            if hasattr(self, "dev_refresh_btn"):
                self.dev_refresh_btn.setEnabled(True)
            if self._dev_mode:
                self._dev_remote = {"ok": False, "error": msg}
                self._recompute_dev_compare()
                self._render_dev_page()

        self.run_async(work, done, failed)

    def _recompute_dev_compare(self):
        if self._dev_local and self._dev_local.get("ok"):
            remote = self._dev_remote if (self._dev_remote and self._dev_remote.get("ok")) else None
            self._dev_compare = devscan.compare(self._dev_local, remote)
        else:
            self._dev_compare = None

    def _render_dev_page(self):
        if not hasattr(self, "dev_card_local"):
            return
        local = self._dev_local
        remote = self._dev_remote
        comp = self._dev_compare

        if local and local.get("ok"):
            c = local.get("counts") or {}
            self.dev_card_local.set_state(
                "%s 工具 / %s op" % (c.get("tools", 0), c.get("ops", 0)),
                "仅 op %s · MCP %s · 扫描 %s" % (c.get("opOnly", 0), c.get("mcpTools", 0), local.get("scannedAt", "?")),
                "accent")
            self.dev_scan_label.setText(
                "本地实时扫描：已开启 · 最近扫描 %s · 工具 %s / op %s"
                % (local.get("scannedAt", "?"), c.get("tools", 0), c.get("ops", 0)))
        elif local and local.get("error"):
            self.dev_card_local.set_state("扫描失败", str(local.get("error"))[:140], "err")
            self.dev_scan_label.setText("本地实时扫描：失败 - " + str(local.get("error"))[:140])
        else:
            self.dev_card_local.set_state("—", "等待本地扫描…", "muted")

        remote_ok = bool(remote and remote.get("ok"))
        if remote_ok:
            c = remote.get("counts") or {}
            self.dev_card_remote.set_state(
                "%s 工具 / %s op" % (c.get("tools", 0), c.get("ops", 0)),
                "仅 op %s · %s @ %s" % (c.get("opOnly", 0), remote.get("ref", "origin/main"), remote.get("shortCommit") or "?"),
                "accent")
        elif remote and (remote.get("error") or remote.get("fetchError")):
            self.dev_card_remote.set_state("云端不可用", str(remote.get("error") or remote.get("fetchError"))[:140], "warn")
        else:
            self.dev_card_remote.set_state("—", "等待云端扫描…", "muted")

        if comp and local and local.get("ok"):
            s = comp.get("summary") or {}
            un = s.get("unuploaded") or {"total": 0, "tools": 0, "ops": 0}
            dirty = s.get("uploadedDirty") or {"total": 0, "tools": 0, "ops": 0}
            if not remote_ok:
                self.dev_card_diff.set_state("待对比", "云端尚未成功扫描", "warn")
            else:
                self.dev_card_diff.set_state(
                    "%d 项未上传" % un.get("total", 0),
                    "工具 %d · op %d · 有本地改动 %d" % (un.get("tools", 0), un.get("ops", 0), dirty.get("total", 0)),
                    "err" if un.get("total") else "ok")
            if remote_ok:
                ahead = remote.get("ahead")
                behind = remote.get("behind")
                if ahead:
                    git_val = "领先 %s" % ahead
                elif behind:
                    git_val = "落后 %s" % behind
                else:
                    git_val = "已同步"
                has_git_diff = bool((ahead or 0) or (behind or 0) or remote.get("dirty"))
                self.dev_card_git.set_state(
                    git_val,
                    "%s @ %s · 工作区改动 %s" % (remote.get("ref", "origin/main"), remote.get("shortCommit") or "?", remote.get("dirty", 0)),
                    "warn" if has_git_diff else "ok")
            else:
                self.dev_card_git.set_state("—", "云端仓库不可用", "muted")
        else:
            self.dev_card_diff.set_state("—", "等待扫描", "muted")
            self.dev_card_git.set_state("—", "等待云端扫描", "muted")

        if remote_ok:
            lines = [
                "云端引用：%s @ %s" % (remote.get("ref", "origin/main"), remote.get("shortCommit") or "?"),
                "扫描时间：%s · 本地 HEAD 领先 %s / 落后 %s · 工作区改动 %s"
                % (remote.get("scannedAt", "?"), remote.get("ahead"), remote.get("behind"), remote.get("dirty", 0)),
            ]
            if remote.get("remoteUrl"):
                lines.append("远端：%s" % remote.get("remoteUrl"))
            if remote.get("stale"):
                lines.append("警告：本次 git fetch 失败，以下基于上次同步的远端引用：%s" % (remote.get("fetchError") or "未知错误"))
            self.dev_remote_label.setText("\n".join(lines))
        elif remote:
            msg = remote.get("error") or remote.get("fetchError") or "未知错误"
            self.dev_remote_label.setText("云端仓库：扫描失败\n%s" % msg)
        else:
            self.dev_remote_label.setText("云端仓库：尚未扫描")
        self._render_dev_table()

    def _render_dev_table(self):
        if not hasattr(self, "dev_table"):
            return
        comp = self._dev_compare or {}
        items = list(comp.get("items") or [])
        remote_only = list(comp.get("remoteOnly") or [])
        mode = self.dev_filter.currentData() if hasattr(self, "dev_filter") else "pending"
        if mode == "pending":
            rows = [r for r in items if r.get("status") in ("unuploaded", "uploaded_dirty", "unknown")]
        elif mode == "unuploaded":
            rows = [r for r in items if r.get("status") == "unuploaded"]
        elif mode == "uploaded_dirty":
            rows = [r for r in items if r.get("status") == "uploaded_dirty"]
        elif mode == "all":
            rows = items
        elif mode == "uploaded":
            rows = [r for r in items if r.get("status") == "uploaded"]
        elif mode == "remote_only":
            rows = remote_only
        else:
            rows = items

        status_meta = {
            "unuploaded": ("未上传", theme.COLORS["err"]),
            "uploaded_dirty": ("有本地改动", theme.COLORS["warn"]),
            "uploaded": ("已上传", theme.COLORS["ok"]),
            "remote_only": ("云端独有", theme.COLORS["accent"]),
            "unknown": ("待对比", theme.COLORS["muted"]),
        }
        self.dev_table.setRowCount(0)
        for row in rows:
            r = self.dev_table.rowCount()
            self.dev_table.insertRow(r)
            text, color = status_meta.get(row.get("status"), (str(row.get("status") or "—"), theme.COLORS["muted"]))
            cells = [text, row.get("name", ""), "工具" if row.get("type") == "tool" else "op",
                     row.get("package", ""), row.get("file", "")]
            for col, value in enumerate(cells):
                item = QTableWidgetItem(str(value or ""))
                if col == 0:
                    item.setForeground(QColor(color))
                self.dev_table.setItem(r, col, item)

        if not comp:
            hint = "尚未扫描；开启开发者模式后自动刷新。"
        else:
            s = comp.get("summary") or {}
            local_s = s.get("local") or {}
            remote_s = s.get("remote") or {}
            hint = "共显示 %d 项 · 本地 %s 工具 / %s op · 云端 %s 工具 / %s op" % (
                len(rows), local_s.get("tools", 0), local_s.get("ops", 0),
                remote_s.get("tools", "—"), remote_s.get("ops", "—"))
        self.dev_table_hint.setText(hint)

    def copy_dev_unuploaded(self):
        comp = self._dev_compare or {}
        rows = [r for r in (comp.get("items") or []) if r.get("status") in ("unuploaded", "uploaded_dirty")]
        if not rows:
            QApplication.clipboard().setText("未上传 / 待推送：无")
            self.statusBar().showMessage("没有未上传或待推送项")
            return
        lines = ["未上传 / 待推送（%d 项）：" % len(rows)]
        for r in rows:
            label = "未上传" if r.get("status") == "unuploaded" else "有本地改动"
            kind = "工具" if r.get("type") == "tool" else "op"
            lines.append("[%s] %s %s (%s) %s" % (label, kind, r.get("name"), r.get("package"), r.get("file")))
        QApplication.clipboard().setText("\n".join(lines))
        self.statusBar().showMessage("已复制未上传 / 待推送清单：%d 项" % len(rows))

    @staticmethod
    def _agent_card_state(cfg: dict, snap: dict) -> tuple:
        """开始页「Agent 接入」卡片：以实时 MCP 快照为准，技能目录只作补充说明。"""
        snap = snap or {}
        agents = snap.get("agents") or []
        skills = cfg.get("skillAgents") or []
        installed = [s for s in skills if s.get("installed")]
        skill_note = ("技能 %d/%d" % (len(installed), len(skills))) if skills else "技能未检测"
        primary = next((a for a in agents if a.get("primary")), None)
        connected = [a for a in agents if a.get("pids")]
        if primary:
            pid = (primary.get("pids") or ["—"])[0]
            others = len(connected) - 1
            extra = " · 另有 %d 个待命" % others if others > 0 else ""
            return ("已接入",
                    "%s 占用中 · MCP PID %s%s · %s" % (
                        primary.get("label") or primary.get("id"), pid, extra, skill_note),
                    "ok")
        if connected:
            agent = connected[0]
            pids = agent.get("pids") or []
            return ("待命",
                    "%s 已连接 · MCP PID %s · 等待接管 · %s" % (
                        agent.get("label") or agent.get("id"), pids[0] if pids else "—", skill_note),
                    "ok")
        configured = snap.get("configuredAgents") or []
        if configured:
            label = configured[0]
            for agent in agents:
                if agent.get("id") == configured[0]:
                    label = agent.get("label") or label
                    break
            else:
                for host in snap.get("hostAgents") or []:
                    if host.get("id") == configured[0] and host.get("label"):
                        label = host.get("label")
                        break
            return ("未连接", "%s 已配置但未连接 · %s" % (label, skill_note), "warn")
        hosts = [h for h in (snap.get("hostAgents") or []) if h.get("online")]
        if hosts:
            label = hosts[0].get("label") or hosts[0].get("id")
            return ("待接入", "%s 宿主在线，未连接 MCP · %s" % (label, skill_note), "warn")
        if installed:
            labels = "、".join(str(s.get("label") or s.get("id")) for s in installed)
            return ("已装技能", "%s 技能已就绪 · 未检测到 Agent 连接" % labels, "warn")
        return ("未接入", "未检测到 Agent 连接；可在设置页查看各宿主技能目录", "warn")

    @staticmethod
    def _bridge_activity_info(health):
        if not health:
            return "offline", "桥：离线", "未检测到本地桥", theme.COLORS["err"]
        if not isinstance(health, dict):
            health = {}
        op = health.get("op") if isinstance(health.get("op"), dict) else {}
        lease = health.get("lease") if isinstance(health.get("lease"), dict) else {}
        op_name = str(op.get("name") or "").strip()
        if not op_name:
            jobs = health.get("jobs") if isinstance(health.get("jobs"), dict) else {}
            active = jobs.get("active") if isinstance(jobs.get("active"), dict) else {}
            op_name = str(active.get("op") or "").strip()
        if op_name:
            try:
                elapsed_s = float(op.get("elapsedSec"))
            except (TypeError, ValueError):
                elapsed_s = None
            tip = "本地桥正在执行 %s" % op_name
            if elapsed_s is not None:
                tip += " · 已运行 %.1f 秒" % elapsed_s
            if op.get("progress_stalled"):
                tip += " · 长时间无新输出，但仍在运行"
            tip += " · 同时只接受一个 op，其他请求会收到 BUSY"
            shown_name = op_name if len(op_name) <= 24 else op_name[:23] + "…"
            return "busy", "桥：正在活动 · %s" % shown_name, tip, theme.COLORS["warn"]
        if lease.get("active"):
            holder = str(lease.get("holder") or "未命名会话").strip() or "未命名会话"
            try:
                remain = float(lease.get("remainingSec") or 0.0)
            except (TypeError, ValueError):
                remain = 0.0
            tip = "本地桥已被 %s 短时预约" % holder
            if remain > 0:
                tip += " · 剩余 %.1f 秒" % remain
            tip += " · 预约期间其他 op 请求会收到 BUSY"
            shown_holder = holder if len(holder) <= 20 else holder[:19] + "…"
            return "lease", "桥：已预约 · %s" % shown_holder, tip, theme.COLORS["accent2"]
        ops = health.get("opCount")
        label = "桥：在线"
        if ops not in (None, ""):
            label += " · %s ops" % ops
        tip = "本地桥空闲，等待调用"
        if ops not in (None, ""):
            tip += " · 累计 %s 次 op" % ops
        return "idle", label, tip, theme.COLORS["ok"]

    def _apply_bridge_activity_health(self, health):
        state, label, tip, color = self._bridge_activity_info(health)
        self._bridge_activity_state = state
        self._bridge_activity_color = color
        self.side_bridge.setText(label)
        self.side_bridge.setToolTip(tip)
        self.side_dot.setToolTip(tip)
        if state in ("busy", "lease"):
            self.side_bridge.setStyleSheet("font-size: 12px; font-weight: 700; color: %s;" % color)
            if not self._bridge_breath_timer.isActive():
                self._bridge_breath_phase = 0.0
                self._bridge_breath_timer.start()
            self._tick_bridge_breath()
            return
        self._bridge_breath_timer.stop()
        self.side_dot.setStyleSheet("color: %s; font-size: 11px;" % color)
        self.side_bridge.setStyleSheet("font-size: 12px; font-weight: 600;")

    def _tick_bridge_breath(self):
        if self._bridge_activity_state not in ("busy", "lease"):
            self._bridge_breath_timer.stop()
            return
        self._bridge_breath_phase = (self._bridge_breath_phase + 0.22) % (2.0 * math.pi)
        level = 0.30 + 0.70 * ((math.sin(self._bridge_breath_phase) + 1.0) / 2.0)
        base = QColor(self._bridge_activity_color)
        bg = QColor(theme.COLORS["bg"])
        r = int(round(bg.red() + (base.red() - bg.red()) * level))
        g = int(round(bg.green() + (base.green() - bg.green()) * level))
        b = int(round(bg.blue() + (base.blue() - bg.blue()) * level))
        self.side_dot.setStyleSheet("color: #%02X%02X%02X; font-size: 12px;" % (r, g, b))

    def _poll_bridge_activity(self):
        if self._bridge_activity_polling:
            return
        self._bridge_activity_polling = True

        def work():
            return backend.BridgeClient().health(timeout=0.25)

        def done(health):
            self._bridge_activity_polling = False
            self._apply_bridge_activity_health(health)

        def failed(_message):
            self._bridge_activity_polling = False

        self.run_async(work, done, failed)

    def _apply_state(self, state: dict):
        h = state.get("health")
        cfg = state.get("settings") or {}
        self._settings_cache = cfg
        if state.get("agents"):
            self._last_agent_snapshot = state.get("agents") or {}
        if h:
            self._bridge_online = True
            port = h.get("port") or state.get("port") or "?"
            op_count = h.get("opCount")
            pid = h.get("pid")
            self._bridge_op_count = op_count
            self.client.port = int(port) if str(port).isdigit() else self.client.port
            extra = ""
            if op_count not in (None, ""):
                extra += " · %s ops" % op_count
            if pid not in (None, ""):
                extra += " · PID %s" % pid
            self.card_bridge.set_state("在线", "127.0.0.1:%s%s" % (port, extra), "ok")
            self._apply_bridge_activity_health(h)
            self._bridge_starting = False
        else:
            self._bridge_online = False
            self._bridge_op_count = None
            self.client.port = None
            self.card_bridge.set_state("离线", "未检测到本地桥；点击「一键启动本地桥」即可拉起", "err")
            self._apply_bridge_activity_health(None)
        self._sync_bridge_actions()

        sw_running = bool(state.get("sw"))
        self._sw_running = sw_running
        sw_exe = cfg.get("swExe") or ""
        sw_sub = ("进程运行中 · " + Path(sw_exe).name) if sw_running and sw_exe else (
            "SLDWORKS.exe 运行中" if sw_running else ("已配置 sw_exe" if sw_exe else "未配置 sw_exe"))
        self.card_sw.set_state("运行中" if sw_running else "未启动", sw_sub, "ok" if sw_running else "muted")

        a_state, a_sub, a_tone = self._agent_card_state(cfg, getattr(self, "_last_agent_snapshot", None) or {})
        self.card_agent.set_state(a_state, a_sub, a_tone)

        repo_target = backend.repo_download_target(self._download_dir_text())
        repo_ok = repo_target.is_dir()
        if repo_ok:
            self.card_repo.set_state("已下载", str(repo_target), "ok")
        else:
            self.card_repo.set_state("未下载", "下载 main 分支源码到 " + self._download_dir_text(), "warn")

        self._fill_failures(state.get("fails") or [])
        if hasattr(self, "agent_table") and state.get("agents") is not None:
            self._render_agent_state(state.get("agents") or {})
        self._refresh_settings_view(cfg)
        self._refresh_start_state()
        self.poll_label.setText("最近刷新 " + time.strftime("%H:%M:%S"))

    def _sync_bridge_actions(self):
        offline = not self._bridge_online
        for attr in ("start_bridge_btn", "side_bridge_btn"):
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            btn.setVisible(offline)
            btn.setEnabled(offline and not self._bridge_starting)
            btn.setText("正在启动本地桥…" if self._bridge_starting else "一键启动本地桥")
        hint = getattr(self, "bridge_action_hint", None)
        if hint is not None:
            hint.setVisible(offline)
            if offline:
                hint.setText("本地桥未运行：Dock 可以直接一键拉起，不需要让工作站执行命令。")

    # ---------------------------------------------------------------- log monitor
    @staticmethod
    def _log_event_key(ev: dict) -> str:
        """稳定的事件指纹，用于跨重启记住已读/已清除日志。"""
        return _log_event_key_cached(
            str(ev.get("source") or ""),
            str(ev.get("t") or "")[:19],
            str(ev.get("level") or ""),
            str(ev.get("op") or ""),
            str(ev.get("code") or ""),
            str(ev.get("text") or "")[:240],
        )

    def _log_state_path(self) -> Path:
        work = str(self._settings_cache.get("work") or "").strip()
        base = (Path(os.path.expandvars(os.path.expanduser(work))) if work
                else Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "sw-forge")
        return base / "forge-dock-log-state.json"

    def _load_log_state(self):
        read, cleared = {}, {}

        def _as_map(value):
            if isinstance(value, dict):
                out = {}
                for k, v in value.items():
                    if isinstance(k, str) and k:
                        out[k] = float(v) if isinstance(v, (int, float)) else 0.0
                return out
            if isinstance(value, list):
                return {str(k): 0.0 for k in value if isinstance(k, str) and k}
            return {}

        try:
            path = self._log_state_path()
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    read = _as_map(raw.get("read"))
                    cleared = _as_map(raw.get("cleared"))
        except Exception:  # noqa: BLE001
            pass
        self._read_log_keys = read
        self._cleared_log_keys = cleared

    def _save_log_state(self):
        try:
            path = self._log_state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            limit = 4000

            def _trim(mapping):
                return {k: v for k, v in sorted(mapping.items(), key=lambda kv: kv[1])[-limit:]}

            payload = {
                "version": 1,
                "read": _trim(self._read_log_keys),
                "cleared": _trim(self._cleared_log_keys),
            }
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            pass

    def _kept_log_events(self, events):
        return [ev for ev in (events or [])
                if isinstance(ev, dict) and self._log_event_key(ev) not in self._cleared_log_keys]

    def _log_counts(self) -> dict:
        counts = {"error": 0, "guard": 0, "warn": 0, "info": 0, "total": len(self._log_events)}
        for ev in self._log_events:
            lvl = ev.get("level")
            if lvl in counts and lvl != "total":
                counts[lvl] += 1
        return counts

    def _unread_log_count(self, events=None) -> int:
        rows = self._log_events if events is None else events
        return sum(1 for ev in rows if self._log_event_key(ev) not in self._read_log_keys)

    def _read_log_count(self) -> int:
        return sum(1 for ev in self._log_events if self._log_event_key(ev) in self._read_log_keys)

    def poll_monitor(self):
        if self._monitor_polling:
            return
        self._monitor_polling = True
        initial = not self._monitor_ready
        logs_dir = self._settings_cache.get("logs") or ""

        def work():
            if logs_dir:
                self._monitor.set_logs_dir(logs_dir)
            return self._monitor.poll(initial=initial)

        self.run_async(work, self._on_monitor_result, self._on_monitor_error, self._end_monitor_poll)

    def _end_monitor_poll(self):
        self._monitor_polling = False

    def _append_runtime_log_event(self, ev):
        if not isinstance(ev, dict):
            return
        if self._log_event_key(ev) in self._cleared_log_keys:
            return
        self._log_events.append(ev)
        if len(self._log_events) > 3000:
            self._log_events = self._log_events[-3000:]
        self._schedule_log_ui_refresh()
        if ev.get("alert"):
            self._handle_log_alerts([ev])

    def _on_monitor_error(self, message: str):
        self._monitor_poll_failures += 1
        self._dock_life.note_error(message)
        self.statusBar().showMessage("日志监控失败：%s" % message[:140])
        if self._monitor_poll_failures >= 3:
            ev = self._monitor.record_poll_failure(message)
            if ev:
                self._append_runtime_log_event(ev)

    def _on_monitor_result(self, result):
        if not isinstance(result, dict):
            return
        if self._monitor_poll_failures:
            self._monitor_poll_failures = 0
            rec = self._monitor.record_poll_recovered()
            if rec:
                self._append_runtime_log_event(rec)
        self._last_monitor_result = result
        if result.get("initial") or not self._monitor_ready:
            self._log_events = self._kept_log_events(result.get("initialEvents"))
            self._checked_log_seqs.clear()
            self._selected_log_event = None
            self._monitor_ready = True
            self._dock_life.note_sync(result, 0)
            self._schedule_log_ui_refresh(0)
            self._rebuild_actions()
            self._update_log_summary(result)
            self._schedule_feature_tree_refresh(300)
            alerts = self._kept_log_events(result.get("alerts"))
            if alerts:
                self._handle_log_alerts(alerts)
            return
        new_events = self._kept_log_events(result.get("newEvents"))
        updated_events = [ev for ev in (result.get("updatedEvents") or [])
                          if isinstance(ev, dict) and self._log_event_key(ev) not in self._cleared_log_keys]
        removed_seqs = {seq for seq in (result.get("removedSeqs") or []) if seq is not None}
        self._dock_life.note_sync(result, len(new_events))
        if removed_seqs:
            self._log_events = [ev for ev in self._log_events
                                if not (isinstance(ev, dict) and ev.get("seq") in removed_seqs)]
            self._checked_log_seqs -= removed_seqs
            if (isinstance(self._selected_log_event, dict)
                    and self._selected_log_event.get("seq") in removed_seqs):
                self._selected_log_event = None
                if hasattr(self, "log_detail"):
                    self.log_detail.clear()
        if new_events:
            self._log_events.extend(new_events)
            if len(self._log_events) > 3000:
                self._log_events = self._log_events[-3000:]
        if updated_events:
            by_seq = {ev.get("seq"): ev for ev in updated_events if ev.get("seq") is not None}
            if by_seq:
                merged = []
                for old in self._log_events:
                    replacement = by_seq.get(old.get("seq")) if isinstance(old, dict) else None
                    merged.append(replacement or old)
                self._log_events = merged
                if (isinstance(self._selected_log_event, dict)
                        and self._selected_log_event.get("seq") in by_seq):
                    self._selected_log_event = by_seq.get(self._selected_log_event.get("seq"))
                    if hasattr(self, "log_detail"):
                        self.log_detail.setPlainText(
                            "\n".join(self._log_event_detail_text(self._selected_log_event)))
        if new_events or updated_events or removed_seqs:
            self._schedule_log_ui_refresh()
            self._rebuild_actions()
            if any(ev.get("source") == "sw_op" and ev.get("op") != "doc_tree" for ev in new_events):
                self._schedule_feature_tree_refresh(700)
        alerts = self._kept_log_events(result.get("alerts"))
        if alerts:
            self._handle_log_alerts(alerts)
        if new_events or updated_events or removed_seqs or alerts:
            self._update_log_summary(result)

    def _update_log_summary(self, result: dict | None = None):
        if result is not None:
            self._last_monitor_result = result
        result = self._last_monitor_result or {}
        counts = self._log_counts()
        err = counts["error"]
        guard = counts["guard"]
        warn = counts["warn"]
        info = counts["info"]
        total = counts["total"]
        unread = self._unread_log_count()
        c = theme.COLORS
        def _count(label, value, color=""):
            if value and color:
                return "%s <span style='color:%s; font-weight:700'>%s</span>" % (label, color, value)
            return "%s %s" % (label, value)

        prefix = ("<span style='color:%s'>日志目录不存在</span> · " % c["err"]) if not result.get("logsDirExists", True) else ""
        parts = [
            _count("错误", err, c["err"]),
            _count("已拦截", guard, c["purple"]),
            _count("警告", warn, c["warn"]),
            _count("信息", info),
            _count("共", total),
        ]
        parts[-1] = "%s 条" % parts[-1]
        health = result.get("health") or {}
        total_src = int(health.get("total") or 0)
        ok_src = int(health.get("ok") or 0)
        if unread:
            parts.append(_count("未读", unread))
        if total_src:
            if ok_src < total_src:
                parts.append("<span style='color:%s'>来源异常 %d/%d</span>" % (
                    c["err"], total_src - ok_src, total_src))
            else:
                parts.append("<span style='color:%s'>来源正常 %d</span>" % (c["ok"], total_src))
        self.log_summary.setText(prefix + " · ".join(parts))
        self.overview_log_summary.setText(
            "错误 %d · 已拦截 %d · 警告 %d · 共 %d 条" % (err, guard, warn, total))
        tips = ["日志目录：%s" % (result.get("logsDir") or "—")]
        for key, info_row in (result.get("sources") or {}).items():
            label = info_row.get("label") or log_monitor.SOURCE_LABELS.get(key, key)
            row_path = info_row.get("path") or "未发现"
            line = "%s：%s" % (label, row_path)
            if not info_row.get("ok"):
                line += "（%s）" % (info_row.get("error") or "读取失败")
            tips.append(line)
        self.log_summary.setToolTip("\n".join(tips))
        self._update_log_action_buttons()

    def _handle_log_alerts(self, alerts: list[dict]):
        if not alerts:
            return
        self._unread_alerts += len(alerts)
        self._update_nav_alert_badge()
        self._update_tray_tooltip()
        first = alerts[-1]
        self._last_alert_event = first
        self._update_bug_alert_banner(first)
        if not self.tray:
            return
        has_err = any(a.get("level") == "error" for a in alerts)
        if self.isActiveWindow() and not has_err:
            return
        body = "%s · %s" % (first.get("sourceLabel") or "", first.get("text") or "")
        if len(alerts) > 1:
            body += "（另有 %d 条）" % (len(alerts) - 1)
        self.tray.showMessage(
            "ForgeDock 日志告警",
            body[:230],
            QSystemTrayIcon.Critical if has_err else QSystemTrayIcon.Warning,
            4500,
        )

    def _update_bug_alert_banner(self, ev: dict | None = None):
        if not hasattr(self, "bug_alert_banner"):
            return
        if not ev:
            self.bug_alert_banner.setVisible(False)
            return
        src = ev.get("sourceLabel") or ev.get("source") or "日志"
        target = ev.get("op") or ev.get("code") or ev.get("kind") or "异常"
        text = "%s · %s · %s" % (src, target, ev.get("text") or "")
        self.bug_alert_label.setText("● 检测到新错误：" + text[:180])
        self.bug_alert_label.setToolTip(text)
        self.bug_alert_banner.setVisible(True)

    def on_use_last_alert_bug(self):
        if not self._last_alert_event:
            QMessageBox.information(self, "Bug 报告", "当前没有新的错误告警。")
            return
        self._prefill_bug_from_event(self._last_alert_event)
        self.statusBar().showMessage("已用最新错误告警预填 Bug 表单")

    def _mark_alerts_read(self):
        if self._unread_alerts:
            self._unread_alerts = 0
            self._update_nav_alert_badge()
            self._update_tray_tooltip()

    def _update_nav_alert_badge(self):
        if not hasattr(self, "log_nav_btn"):
            return
        text = PAGE_META[2][0]
        if self._unread_alerts > 0:
            text += "  ● %d" % min(self._unread_alerts, 99)
            self.log_nav_btn.setStyleSheet("color: #FF5C6C; font-weight: 800;")
        else:
            self.log_nav_btn.setStyleSheet("")
        self.log_nav_btn.setText(text)

    def _update_tray_tooltip(self):
        if not self.tray:
            return
        tip = "ForgeDock · 锻坞"
        if self._unread_alerts > 0:
            tip += " · %d 条未读告警" % self._unread_alerts
        self.tray.setToolTip(tip)

    def _render_overview_logs(self, force: bool = False):
        if not hasattr(self, "overview_log"):
            return
        if not force and hasattr(self, "stack") and self.stack.currentIndex() not in (0, 2):
            self._overview_ui_dirty = True
            return
        self._overview_ui_dirty = False
        lines = []
        for ev in self._log_events[-120:]:
            t = str(ev.get("t") or "")
            short_t = t[11:19] if len(t) >= 19 else t
            tag = {"error": "ERR ", "guard": "GUARD", "warn": "WARN", "info": "INFO"}.get(ev.get("level"), "INFO")
            lines.append("%s %s [%s] %s" % (
                short_t, tag, ev.get("sourceLabel") or ev.get("source") or "?", ev.get("text") or ""))
        text = "\n".join(lines) or "暂无日志，等待 SW / Agent 活动…"
        if text != self.overview_log.toPlainText():
            self.overview_log.setPlainText(text)
            self.overview_log.verticalScrollBar().setValue(
                self.overview_log.verticalScrollBar().maximum())

    def _filtered_log_events(self):
        source = self.log_source.currentData() if hasattr(self, "log_source") else "all"
        level = self.log_level.currentData() if hasattr(self, "log_level") else "all"
        only_abnormal = bool(self.log_only_abnormal.isChecked()) if hasattr(self, "log_only_abnormal") else False
        query = (self.log_search.text().strip().lower() if hasattr(self, "log_search") else "")
        out = []
        for ev in self._log_events:
            if source and source != "all" and ev.get("source") != source:
                continue
            if level and level != "all" and ev.get("level") != level:
                continue
            if only_abnormal and ev.get("level") not in ("error", "guard", "warn"):
                continue
            if query:
                hay = " ".join([
                    str(ev.get("text") or ""), str(ev.get("op") or ""), str(ev.get("code") or ""),
                    str(ev.get("sourceLabel") or ""), str(ev.get("kind") or ""), str(ev.get("t") or ""),
                ]).lower()
                if query not in hay:
                    continue
            out.append(ev)
        return out

    def _render_log_table(self, *_args, force: bool = False):
        if not hasattr(self, "log_table") or not hasattr(self, "log_detail"):
            return
        if not force and hasattr(self, "stack") and self.stack.currentIndex() != 2:
            self._log_ui_dirty = True
            return
        self._log_ui_dirty = False
        target_seq = self._selected_log_event.get("seq") if self._selected_log_event else None
        multi = bool(self.log_multi.isChecked()) if hasattr(self, "log_multi") else False
        rows = self._filtered_log_events()
        shown = rows[-LOG_VISIBLE_ROWS:]
        live_seqs = {ev.get("seq") for ev in self._log_events if ev.get("seq") is not None}
        self._checked_log_seqs &= live_seqs
        self.log_table.setColumnHidden(0, not multi)
        sm = self.log_table.selectionModel()
        sm.blockSignals(True)
        self.log_model.set_events(
            shown, show_multi=multi,
            checked_seqs=self._checked_log_seqs, read_keys=self._read_log_keys)
        target_row = None
        if target_seq is not None:
            for idx, ev in enumerate(shown):
                if ev.get("seq") == target_seq:
                    target_row = idx
                    break
        if target_row is not None:
            self.log_table.selectRow(target_row)
        else:
            self._selected_log_event = None
            self.log_detail.clear()
        sm.blockSignals(False)
        self._update_log_bug_button()
        self._update_log_action_buttons(rows)
        if target_row is not None:
            self.log_table.scrollTo(self.log_model.index(target_row, 1))
        elif self.log_follow.isChecked() and self.log_model.rowCount():
            self.log_table.scrollToBottom()

    def _update_log_action_buttons(self, filtered=None):
        if hasattr(self, "log_read_all_btn"):
            if filtered is None:
                filtered = self._filtered_log_events()
            unread_filtered = self._unread_log_count(filtered)
            self.log_read_all_btn.setEnabled(unread_filtered > 0)
            self.log_read_all_btn.setToolTip(
                "将当前筛选结果中的 %d 条未读日志标记为已读" % unread_filtered
                if unread_filtered else "当前筛选结果没有未读日志")
        if hasattr(self, "log_clear_read_btn"):
            n = self._read_log_count()
            self.log_clear_read_btn.setText("清除已读（%d）" % n if n else "清除已读")
            self.log_clear_read_btn.setEnabled(n > 0)

    def _update_log_bug_button(self):
        if not hasattr(self, "log_bug_btn"):
            return
        multi = bool(self.log_multi.isChecked()) if hasattr(self, "log_multi") else False
        if multi:
            n = len(self._checked_log_seqs)
            self.log_bug_btn.setText("合并生成 Bug 报告（已选 %d 条）" % n)
            self.log_bug_btn.setEnabled(n > 0)
            if hasattr(self, "log_checked_label"):
                self.log_checked_label.setText("已勾选 %d 条异常，将合并成一份报告" % n)
                self.log_checked_label.setVisible(True)
        else:
            self.log_bug_btn.setText("用选中日志生成 Bug 报告")
            self.log_bug_btn.setEnabled(self._selected_log_event is not None)
            if hasattr(self, "log_checked_label"):
                self.log_checked_label.setVisible(False)

    def on_log_multi_toggled(self, checked):
        if not hasattr(self, "log_table"):
            return
        self._render_log_table()

    def on_log_item_changed(self, item):
        # 兼容旧调用：勾选现在由 LogTableModel.setData 处理。
        return

    def on_log_selected(self, *_args):
        rows = self.log_table.selectionModel().selectedRows()
        if not rows:
            self._selected_log_event = None
            self.log_detail.clear()
            self._update_log_bug_button()
            return
        row = rows[0].row()
        ev = self.log_model.event_at(row)
        self._selected_log_event = ev if isinstance(ev, dict) else None
        self._update_log_bug_button()
        if not self._selected_log_event:
            self.log_detail.clear()
            return
        ev = self._selected_log_event
        key = self._log_event_key(ev)
        if key not in self._read_log_keys:
            self._read_log_keys[key] = time.time()
            self._save_log_state()
            self.log_model.refresh_roles([row])
            self._update_log_summary()
        lines = self._log_event_detail_text(ev)
        self.log_detail.setPlainText("\n".join(lines))

    @staticmethod
    def _log_event_detail_text(ev: dict) -> list[str]:
        lines = [
            "时间：%s" % (ev.get("t") or ""),
            "级别：%s" % log_monitor.LEVEL_LABELS.get(ev.get("level"), ev.get("level") or ""),
            "来源：%s" % (ev.get("sourceLabel") or ev.get("source") or ""),
        ]
        if ev.get("op"):
            lines.append("op：%s" % ev.get("op"))
        if ev.get("code"):
            lines.append("错误码：%s" % ev.get("code"))
        lines.append("内容：%s" % (ev.get("text") or ""))
        if ev.get("repeatCount"):
            lines.append("连续次数：%s（最近合并 %s）" % (
                ev.get("repeatCount"), ev.get("lastT") or ""))
        if isinstance(ev.get("device"), dict):
            lines.append("设备状态：" + sysmonitor.format_device_line(ev.get("device")))
        raw = str(ev.get("raw") or "")
        if raw and raw != str(ev.get("text") or ""):
            lines.append("原始：%s" % raw[:1400])
        return lines

    def _prefill_bug_from_event(self, ev: dict):
        if ev:
            self._prefill_bug_from_events([ev])

    def _prefill_bug_from_events(self, events: list[dict]):
        events = [e for e in (events or []) if isinstance(e, dict)]
        if not events:
            return
        self.switch_page(1)
        first = events[0]
        src = first.get("sourceLabel") or first.get("source") or "日志"
        ops, codes = [], []
        for ev in events:
            op = str(ev.get("op") or "").strip()
            code = str(ev.get("code") or "").strip()
            if op and op not in ops:
                ops.append(op)
            if code and code not in codes:
                codes.append(code)
        if len(events) == 1:
            ev = first
            title_tail = str(ev.get("op") or ev.get("code") or ev.get("kind") or "日志异常")
            title = "[%s] %s" % (src, title_tail)
            desc = "来自 ForgeDock 实时日志监控：\n时间：%s\n来源：%s\n内容：%s" % (
                ev.get("t") or "", src, ev.get("text") or "")
            steps = "复现对应操作\n在 ForgeDock「日志监控」页观察到该条日志"
            actual = str(ev.get("text") or "")[:300]
        else:
            title_tail = ops[0] if ops else (codes[0] if codes else "日志异常")
            title = "[多日志] %d 条异常：%s" % (len(events), title_tail)
            lines = ["来自 ForgeDock 实时日志监控（共 %d 条）：" % len(events)]
            for i, ev in enumerate(events, 1):
                meta = []
                if ev.get("op"):
                    meta.append("op=%s" % ev.get("op"))
                if ev.get("code"):
                    meta.append("code=%s" % ev.get("code"))
                head = "[%d] %s | %s" % (
                    i, ev.get("t") or "", ev.get("sourceLabel") or ev.get("source") or "")
                if meta:
                    head += " | " + " ".join(meta)
                lines.append(head)
                lines.append("内容：%s" % (ev.get("text") or ""))
            desc = "\n".join(lines)
            steps = "复现对应操作\n在 ForgeDock「日志监控」页勾选这 %d 条异常日志并合并上报" % len(events)
            actual = "共 %d 条异常；首条：%s" % (len(events), str(first.get("text") or "")[:280])
        self.bug_title.setText(title[:120])
        self.bug_desc.setPlainText(desc)
        self.bug_severity.setCurrentText(
            "high" if any(ev.get("level") == "error" for ev in events) else "normal")
        self.bug_op.setText(", ".join(ops)[:200])
        self.bug_code.setText(", ".join(codes)[:200])
        msg = str(first.get("text") or "")[:300]
        if len(events) > 1:
            msg = "共 %d 条；首条：%s" % (len(events), msg[:260])
        self.bug_msg.setText(msg[:300])
        self.bug_steps.setPlainText(steps)
        self.bug_actual.setText(actual[:300])
        if hasattr(self, "bug_adv_toggle"):
            self.bug_adv_toggle.setChecked(False)
        if hasattr(self, "bug_privacy_ack"):
            self.bug_privacy_ack.setChecked(False)

    def _checked_log_events(self) -> list[dict]:
        if not self._checked_log_seqs:
            return []
        picked = [ev for ev in self._log_events if ev.get("seq") in self._checked_log_seqs]
        picked.sort(key=lambda ev: (ev.get("seq") or 0))
        return picked

    def on_log_use_bug(self):
        if hasattr(self, "log_multi") and self.log_multi.isChecked():
            events = self._checked_log_events()
            if not events:
                QMessageBox.information(self, "Bug 报告", "请先勾选要合并的日志。")
                return
            self._prefill_bug_from_events(events)
            self.statusBar().showMessage("已合并 %d 条日志预填 Bug 表单" % len(events))
            return
        ev = self._selected_log_event
        if not ev:
            return
        self._prefill_bug_from_events([ev])
        self.statusBar().showMessage("已用选中的日志预填 Bug 表单")

    def on_mark_all_logs_read(self):
        targets = self._filtered_log_events()
        now = time.time()
        changed = 0
        for ev in targets:
            key = self._log_event_key(ev)
            if key not in self._read_log_keys:
                self._read_log_keys[key] = now
                changed += 1
        if not changed:
            self.statusBar().showMessage("当前筛选结果没有未读日志")
            return
        self._save_log_state()
        self._render_log_table()
        self._update_log_summary()
        self.statusBar().showMessage("已将 %d 条筛选结果标记为已读，可点“清除已读”移除" % changed)

    def on_clear_read_logs(self):
        to_clear = [ev for ev in self._log_events
                    if self._log_event_key(ev) in self._read_log_keys]
        if not to_clear:
            self.statusBar().showMessage("没有已读日志可清除")
            return
        now = time.time()
        removed_seqs = set()
        for ev in to_clear:
            key = self._log_event_key(ev)
            self._read_log_keys.pop(key, None)
            self._cleared_log_keys[key] = now
            if ev.get("seq") is not None:
                removed_seqs.add(ev.get("seq"))
        self._save_log_state()
        self._log_events = [ev for ev in self._log_events
                            if self._log_event_key(ev) not in self._cleared_log_keys]
        self._checked_log_seqs -= removed_seqs
        if (self._selected_log_event is not None
                and self._log_event_key(self._selected_log_event) in self._cleared_log_keys):
            self._selected_log_event = None
            self.log_detail.clear()
        self._render_log_table()
        self._render_overview_logs()
        self._update_log_summary()
        self._rebuild_actions()
        self.statusBar().showMessage("已清除 %d 条已读日志（重启后不再显示）" % len(to_clear))

    def on_copy_log_filtered(self):
        lines = []
        for r in range(self.log_model.rowCount()):
            vals = [self.log_model.display_text(r, c) for c in range(1, 5)]
            lines.append(" | ".join(vals))
        QApplication.clipboard().setText("\n".join(lines))
        self.statusBar().showMessage("已复制 %d 条筛选结果" % len(lines))

    def on_clear_log_view(self):
        self._log_events.clear()
        self._selected_log_event = None
        self._checked_log_seqs.clear()
        self.log_detail.clear()
        self.log_model.clear()
        self._action_rows = []
        self._unattributed_alerts = []
        self._selected_action = None
        if hasattr(self, "action_detail"):
            self.action_detail.clear()
        if hasattr(self, "action_save_case_btn"):
            self.action_save_case_btn.setEnabled(False)
        self._render_unattributed_alerts()
        self._render_action_stream(force=True)
        self._update_log_bug_button()
        self._update_log_action_buttons([])
        self.log_summary.setText("视图已清空，等待新日志…")
        self.overview_log.clear()

    def _fill_failures(self, rows: list[dict]):
        self.recent_fail_table.setRowCount(0)
        self._selected_failure = None
        self.use_failure_btn.setEnabled(False)
        for row in rows:
            r = self.recent_fail_table.rowCount()
            self.recent_fail_table.insertRow(r)
            vals = [str(row.get("time") or "")[:19], str(row.get("op") or ""),
                    str(row.get("code") or ""), str(row.get("message") or "")]
            for c, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(Qt.UserRole, row)
                tooltip = text if c == 3 else text
                item.setToolTip(tooltip)
                self.recent_fail_table.setItem(r, c, item)

    def on_failure_selected(self):
        rows = self.recent_fail_table.selectionModel().selectedRows()
        if not rows:
            self._selected_failure = None
            self.use_failure_btn.setEnabled(False)
            return
        item = self.recent_fail_table.item(rows[0].row(), 0)
        self._selected_failure = item.data(Qt.UserRole) if item else None
        self.use_failure_btn.setEnabled(self._selected_failure is not None)

    def on_use_failure(self):
        if not self._selected_failure:
            return
        row = self._selected_failure
        self.switch_page(1)
        self.bug_title.setText("%s 失败" % (row.get("op") or "op"))
        self.bug_desc.setPlainText("ForgeDock 捕获到最近失败 op，请补充现象与复现步骤。")
        self.bug_op.setText(str(row.get("op") or ""))
        self.bug_code.setText(str(row.get("code") or ""))
        self.bug_msg.setText(str(row.get("message") or "")[:300])
        self.statusBar().showMessage("已用选中的失败 op 预填 Bug 表单")

    # ---------------------------------------------------------------- actions
    def _show_quick_result(self, title: str, resp):
        ok = bool(isinstance(resp, dict) and resp.get("ok", False))
        dlg = TextDialog(self, title, backend.pretty_json(resp))
        dlg.exec()
        self.statusBar().showMessage("%s：%s" % (title, "OK" if ok else "失败"))
        self._refresh_soon()

    def run_quick_op(self, op: str, args: dict):
        self.statusBar().showMessage("正在执行 %s …" % op)

        def work():
            return self.client.call_op(op, args, timeout=180)

        self.run_async(work, lambda resp, op=op: self._show_quick_result(op + " 返回", resp),
                       self._on_action_error)

    def _on_action_error(self, message: str):
        self.statusBar().showMessage("操作失败：%s" % message[:160])
        QMessageBox.warning(self, "ForgeDock", message)

    def on_start_bridge(self):
        if self._bridge_starting:
            return
        self._bridge_starting = True
        self._sync_bridge_actions()
        self.statusBar().showMessage("正在启动本地桥…")

        def work():
            return backend.start_bridge()

        def done(res):
            code, out = res
            self._bridge_starting = False
            self._sync_bridge_actions()
            self.statusBar().showMessage("启动桥：%s" % ("成功" if code == 0 else "失败（code %s）" % code))
            if code != 0:
                QMessageBox.warning(self, "启动桥失败", out or "未知错误")
            else:
                self._refresh_soon(900)

        def err(message):
            self._bridge_starting = False
            self._sync_bridge_actions()
            self._on_action_error(message)

        self.run_async(work, done, err)

    def on_stop_bridge(self):
        ans = QMessageBox.question(self, "停止桥", "确定停止本地桥吗？正在运行的 op 和 SW 子进程会随之退出。",
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        self.statusBar().showMessage("正在停止桥…")

        def work():
            return backend.stop_bridge()

        def done(res):
            code, out = res
            self.statusBar().showMessage("停止桥：%s" % ("完成" if code == 0 else "失败（code %s）" % code))
            if code != 0:
                QMessageBox.warning(self, "停止桥失败", out or "未知错误")
            self._refresh_soon(500)

        self.run_async(work, done, self._on_action_error)

    def on_reload_bridge(self):
        self.statusBar().showMessage("正在重载桥…")

        def work():
            return backend.reload_bridge()

        def done(res):
            ok, msg = res
            self.statusBar().showMessage(msg)
            if not ok:
                QMessageBox.warning(self, "重载桥失败", msg)
            self._refresh_soon(500)

        self.run_async(work, done, self._on_action_error)

    def on_open_sw(self):
        self.statusBar().showMessage("正在启动 SolidWorks…")

        def work():
            return backend.open_sw()

        def done(res):
            ok, msg = res
            self.statusBar().showMessage(msg)
            if not ok:
                QMessageBox.warning(self, "启动 SolidWorks", msg)
            self._refresh_soon(1000)

        self.run_async(work, done, self._on_action_error)

    def on_sync_skill(self):
        self.statusBar().showMessage("正在同步技能目录…")

        def work():
            return backend.sync_skill_all()

        def done(res):
            code, out = res
            self.statusBar().showMessage("同步技能：%s" % ("完成" if code == 0 else "失败（code %s）" % code))
            dlg = TextDialog(self, "同步技能", out or ("完成" if code == 0 else "失败"))
            dlg.exec()
            self._refresh_soon(300)

        self.run_async(work, done, self._on_action_error)

    def on_copy_mcp(self):
        snap = getattr(self, "_last_agent_snapshot", None) or {}
        aid = str(snap.get("primaryAgent") or "").strip().lower()
        if not aid:
            connected = [a for a in (snap.get("agents") or []) if a.get("pids")]
            aid = str(connected[0].get("id") or "").strip().lower() if connected else ""
        QApplication.clipboard().setText(backend.mcp_config_text(aid))
        self.statusBar().showMessage(
            "已复制 MCP 配置 JSON 到剪贴板" + ("（SW_FORGE_AGENT=%s）" % aid if aid else "（未检测到当前 Agent，未写 SW_FORGE_AGENT）"))

    def _open_path(self, path: str):
        if not path:
            QMessageBox.information(self, "ForgeDock", "路径为空")
            return
        ok, msg = backend.open_path(path)
        if ok:
            self.statusBar().showMessage(msg)
        else:
            QMessageBox.warning(self, "打开路径失败", msg)

    def open_env_dir(self, key: str):
        cfg = self._settings_cache
        if key == "config":
            self._open_path(str(Path(cfg.get("configPath", "")).parent))
        elif key == "work":
            self._open_path(cfg.get("work", ""))
        elif key == "home":
            self._open_path(cfg.get("home", ""))
        elif key == "skill":
            self._open_path(cfg.get("skillDir", ""))

    def _open_agent_skill_dir(self):
        cfg = self._settings_cache or {}
        snap = getattr(self, "_last_agent_snapshot", None) or {}
        primary = str(snap.get("primaryAgent") or "").strip().lower()
        dirs = {str(s.get("id") or "").lower(): s.get("dir") for s in (cfg.get("skillAgents") or [])}
        self._open_path(dirs.get(primary) or cfg.get("skillDir", ""))

    def _download_dir_text(self) -> str:
        return self._download_path or str(backend.default_download_dir())

    def _refresh_download_path_label(self):
        if hasattr(self, "download_path_label"):
            suffix = "（默认）" if not self._download_path else ""
            self.download_path_label.setText("下载保存路径：%s%s" % (self._download_dir_text(), suffix))

    def _refresh_start_state(self):
        if not hasattr(self, "start_title"):
            return
        self._refresh_download_path_label()
        repo_target = backend.repo_download_target(self._download_dir_text())
        repo_ok = repo_target.is_dir()
        repo_version = backend.read_repo_version(repo_target) if repo_ok else ""
        version_label = ("v%s" % repo_version) if repo_version and repo_version != "unknown" else ""
        version_suffix = ("（%s）" % version_label) if version_label else ""
        cfg = self._settings_cache or {}
        snap = getattr(self, "_last_agent_snapshot", None) or {}
        agents = snap.get("agents") or []
        connected = [a for a in agents if a.get("pids")]
        primary = next((a for a in agents if a.get("primary")), None)
        skills = cfg.get("skillAgents") or []
        installed = [s for s in skills if s.get("installed")]
        skill_ok = bool(installed) or bool(cfg.get("skillInstalled"))
        agent_ok = bool(connected) or skill_ok
        if primary:
            agent_note = "%s 占用中（MCP PID %s）" % (
                primary.get("label") or primary.get("id"), (primary.get("pids") or ["—"])[0])
        elif connected:
            agent = connected[0]
            agent_note = "%s 已连接（MCP PID %s）" % (
                agent.get("label") or agent.get("id"), (agent.get("pids") or ["—"])[0])
        elif snap.get("configuredAgents"):
            agent_note = "Agent 已配置但未连接"
        elif installed:
            agent_note = "%s 技能已同步，尚未检测到 MCP 连接" % "、".join(
                str(s.get("label") or s.get("id")) for s in installed)
        else:
            agent_note = "尚未同步任何宿主技能"
        bridge_ok = bool(getattr(self, "_bridge_online", False))

        if hasattr(self, "side_version"):
            if repo_ok:
                shown_version = repo_version if repo_version and repo_version != "unknown" else backend.app_version()
                self.side_version.setText(
                    "ForgeDock %s · SW Forge %s" % (backend.LAUNCHER_VERSION, shown_version))
            else:
                self.side_version.setText(
                    "ForgeDock %s · SW Forge 未下载" % backend.LAUNCHER_VERSION)

        if hasattr(self, "card_repo"):
            if repo_ok:
                sub = ("%s · %s" % (version_label, repo_target)) if version_label else str(repo_target)
                self.card_repo.set_state("已下载", sub, "ok")
            else:
                self.card_repo.set_state("未下载", "下载 main 分支源码到 " + self._download_dir_text(), "warn")
        if not getattr(self, "_repo_downloading", False) and hasattr(self, "download_status_label"):
            self.download_status_label.setText(
                "已下载仓库内容%s" % version_suffix if repo_ok else "尚未下载仓库内容。")
        if hasattr(self, "start_lower"):
            self.start_lower.setVisible(bool(repo_ok))
        if hasattr(self, "_start_layout"):
            self._start_layout.setStretch(self._start_lower_index, 1 if repo_ok else 0)
            self._start_layout.setStretch(self._start_bottom_stretch_index, 0 if repo_ok else 1)
        if hasattr(self, "start_deploy_pill"):
            self.start_deploy_pill.setText("已下载" if repo_ok else "待下载")
            self.start_deploy_pill.setStyleSheet(
                "background: %s; color: #0B1220;" % (theme.COLORS["ok"] if repo_ok else theme.COLORS["warn"]))

        if not repo_ok:
            self.start_pill.setText("待部署")
            self.start_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["warn"])
            self.start_title.setText("尚未部署：先下载仓库内容")
            self.start_desc.setText("确认保存路径后，下载 GitHub main 分支源码。")
        elif not agent_ok:
            self.start_pill.setText("待接入")
            self.start_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["warn"])
            self.start_title.setText("仓库内容已就绪%s，下一步接入 Agent" % version_suffix)
            self.start_desc.setText(
                "已保存到：%s\n到「设置与关于 → Agent 接入」配置技能与 MCP。"
                % repo_target)
        elif bridge_ok:
            self.start_pill.setText("已就绪")
            self.start_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["ok"])
            self.start_title.setText("SW Forge 环境已就绪")
            self.start_desc.setText(
                "仓库 %s、Agent（%s）、本地桥均已就绪。"
                % (version_label or "内容", agent_note))
        else:
            self.start_pill.setText("待连接")
            self.start_pill.setStyleSheet("background: %s; color: #0B1220;" % theme.COLORS["warn"])
            self.start_title.setText("仓库与 Agent 已就绪，本地桥未连接")
            self.start_desc.setText(
                "已保存到：%s%s\n当前 Agent：%s\n点击下方「一键启动本地桥」即可拉起。"
                % (repo_target, version_suffix, agent_note))

    def on_open_download_dir(self):
        target = Path(self._download_dir_text()).expanduser()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "打开下载目录", "无法创建或访问下载目录：%s" % exc)
            return
        self._open_path(str(target))

    def _on_repo_download_progress(self, payload):
        if not hasattr(self, "download_progress"):
            return
        data = payload or {}
        pct = data.get("percent")
        text = data.get("text") or ""
        self.download_progress.setVisible(True)
        if pct is None:
            self.download_progress.setRange(0, 0)
            self.download_progress.setFormat("处理中…")
        else:
            value = max(0, min(100, int(pct)))
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(value)
            self.download_progress.setFormat("%d%%" % value)
        if text:
            self.download_status_label.setText(text)

    def _nearest_existing_dir(self, raw_path: str) -> str:
        p = Path(raw_path).expanduser()
        while not p.exists() and p.parent != p:
            p = p.parent
        return str(p if p.exists() else Path.home())

    def on_set_download_path(self):
        current = self._download_dir_text()
        chosen = QFileDialog.getExistingDirectory(
            self, "设置下载路径", self._nearest_existing_dir(current))
        if not chosen:
            return
        self._download_path = str(Path(chosen).expanduser().resolve())
        self._save_ui_state()
        self._refresh_start_state()
        if hasattr(self, "download_progress"):
            self.download_progress.setVisible(False)
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(0)
        if hasattr(self, "download_status_label"):
            self.download_status_label.setText("下载路径已更新。")
        self.statusBar().showMessage("下载路径已设置为：%s" % self._download_path)

    def on_download_repo(self):
        default_dir = str(backend.default_download_dir())
        dlg = RepoDownloadDialog(self, self._download_dir_text(), default_dir)
        if dlg.exec() != QDialog.Accepted:
            return
        raw = dlg.selected_path()
        try:
            dest = backend.normalize_download_dir(raw).expanduser().resolve()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "下载仓库内容", "下载路径无效：%s" % exc)
            return
        if dest.exists() and not dest.is_dir():
            QMessageBox.warning(self, "下载仓库内容", "下载路径不是文件夹：\n%s" % dest)
            return
        self._download_path = str(dest)
        self._save_ui_state()
        self._refresh_start_state()

        target = dest / backend.DEFAULT_DOWNLOAD_REPO_NAME
        overwrite = False
        if target.exists():
            ans = QMessageBox.question(
                self, "覆盖已有仓库",
                "目标目录已存在：\n%s\n\n是否删除旧目录并重新下载覆盖？" % target,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                self.statusBar().showMessage("已取消下载；下载路径已保存：%s" % dest)
                return
            overwrite = True

        self._repo_downloading = True
        self.download_repo_btn.setEnabled(False)
        self.download_path_btn.setEnabled(False)
        self.download_progress.setVisible(True)
        self.download_progress.setRange(0, 0)
        self.download_progress.setFormat("准备中…")
        self.download_status_label.setText("正在准备下载仓库内容到：%s …" % dest)
        self.statusBar().showMessage("正在下载仓库内容…")
        self._repo_progress_bus = ProgressBus(self)
        self._repo_progress_bus.progress.connect(self._on_repo_download_progress)
        progress_bus = self._repo_progress_bus

        def work():
            return backend.download_repository(
                dest, overwrite=overwrite, progress=progress_bus.progress.emit)

        def done(res):
            res = res or {}
            out_path = res.get("path") or str(target)
            version = res.get("version") or backend.read_repo_version(out_path)
            version_text = ("版本：v%s\n" % version) if version and version != "unknown" else ""
            size_mb = (float(res.get("bytes") or 0) / 1024.0 / 1024.0)
            msg = "下载完成：%s\n%s文件数：%s\n压缩包：%.1f MB" % (
                out_path, version_text, res.get("files", "—"), size_mb)
            self.download_progress.setVisible(True)
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(100)
            self.download_progress.setFormat("100%")
            self.download_status_label.setText(msg.replace("\n", " · "))
            self._refresh_start_state()
            self._refresh_soon(300)
            self.statusBar().showMessage("仓库内容已下载到：%s" % out_path)
            QMessageBox.information(self, "下载仓库内容", msg)

        def failed(msg):
            text = "下载仓库内容失败：%s" % msg
            self.download_progress.setVisible(True)
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(0)
            self.download_progress.setFormat("下载失败")
            self.download_status_label.setText(text)
            self.statusBar().showMessage(text[:140])
            QMessageBox.warning(self, "下载仓库内容", text)

        def finished():
            self._repo_downloading = False
            self.download_repo_btn.setEnabled(True)
            self.download_path_btn.setEnabled(True)

        self.run_async(work, done, failed, finished)

    def on_check_update(self):
        self.update_check_btn.setEnabled(False)
        self.update_label.setText("正在查询 GitHub Releases…")
        self.statusBar().showMessage("正在检查更新…")

        def done(res):
            self.update_check_btn.setEnabled(True)
            res = res or {}
            releases = res.get("releasesUrl") or backend.RELEASES_URL
            if not res.get("ok"):
                msg = "检查更新失败：%s\n发布页：%s" % (res.get("error") or "未知错误", releases)
                self._update_status_override = msg
                self.update_label.setText(msg)
                self.statusBar().showMessage("检查更新失败")
                QMessageBox.warning(self, "检查更新", msg)
                return
            tag = res.get("tag") or ("v" + str(res.get("version") or ""))
            cur = res.get("currentVersion") or backend.app_version()
            url = res.get("url") or releases
            self._latest_release_url = url
            if res.get("hasUpdate"):
                msg = "发现新版本：%s（当前 %s）\n下载页面：%s" % (tag, cur, url)
                self.statusBar().showMessage("发现新版本 %s" % tag)
            else:
                msg = "已是最新版本（当前 %s，最新 Release %s）\n发布页：%s" % (cur, tag, releases)
                self.statusBar().showMessage("已是最新版本")
            self._update_status_override = msg
            self.update_label.setText(msg)
            QMessageBox.information(self, "检查更新", msg)

        def failed(msg):
            self.update_check_btn.setEnabled(True)
            msg = "检查更新失败：%s" % msg
            self._update_status_override = msg + "\n发布页：" + backend.RELEASES_URL
            self.update_label.setText(self._update_status_override)
            self.statusBar().showMessage(msg[:140])
            QMessageBox.warning(self, "检查更新", msg)

        self.run_async(backend.check_latest_release, done, failed)

    def on_open_releases(self):
        url = self._latest_release_url or backend.RELEASES_URL
        if QDesktopServices.openUrl(QUrl(url)):
            self.statusBar().showMessage("已打开 Release 页面：%s" % url)
        else:
            QMessageBox.warning(self, "打开发布页失败", url)

    # ---------------------------------------------------------------- console
    def _load_ops_list(self):
        ops = backend.contract_ops()
        if not ops:
            try:
                resp = self.client.get("/ops", timeout=2)
                by_file = (resp.get("data") or {}).get("byFile") or {}
                ops = [{"name": name, "doc": "", "file": fname} for fname, names in by_file.items() for name in names]
            except Exception:  # noqa: BLE001
                ops = []
        self._ops_cache = sorted(ops, key=lambda o: str(o.get("name") or ""))
        self._populate_op_list("")

    def _populate_op_list(self, query: str):
        q = (query or "").strip().lower()
        self.op_list.blockSignals(True)
        self.op_list.clear()
        count = 0
        for op in self._ops_cache:
            name = str(op.get("name") or "")
            doc = str(op.get("doc") or "")
            if q and q not in name.lower() and q not in doc.lower():
                continue
            item = QListWidgetItem(name)
            item.setToolTip(doc or name)
            item.setData(Qt.UserRole, op)
            self.op_list.addItem(item)
            count += 1
        self.op_list.blockSignals(False)
        self.op_count_label.setText("共 %d 个 op，匹配 %d 个" % (len(self._ops_cache), count))
        if self.op_list.count():
            self.op_list.setCurrentRow(0)

    def filter_ops(self, text: str):
        self._populate_op_list(text)

    def on_op_selected(self, current, previous=None):
        if not current:
            return
        op = current.data(Qt.UserRole) or {}
        name = op.get("name") or current.text()
        self.op_title.setText(name)
        desc = op.get("doc") or "（contract.json 没有摘要）"
        pkg = op.get("package") or ""
        file = op.get("file") or ""
        extra = "  ·  %s / %s" % (pkg, file) if pkg or file else ""
        self.op_desc.setText(desc + extra)

    def apply_preset(self):
        label = self.preset_combo.currentText()
        for text, op, args_text in PRESETS:
            if text == label:
                self.console_args.setPlainText(args_text)
                self.select_op(op)
                self.statusBar().showMessage("已填入模板：%s" % op)
                return

    def select_op(self, name: str):
        for i in range(self.op_list.count()):
            item = self.op_list.item(i)
            op = item.data(Qt.UserRole) or {}
            if op.get("name") == name:
                self.op_list.setCurrentItem(item)
                self.op_list.scrollToItem(item)
                return

    def on_console_run(self):
        item = self.op_list.currentItem()
        if not item:
            QMessageBox.information(self, "操作台", "先在左侧选择一个 op")
            return
        op = (item.data(Qt.UserRole) or {}).get("name") or item.text()
        raw = self.console_args.toPlainText().strip() or "{}"
        try:
            args = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "参数 JSON 无效", str(exc))
            return
        if not isinstance(args, dict):
            QMessageBox.warning(self, "参数 JSON 无效", "最外层必须是对象 {...}")
            return
        self.console_run_btn.setEnabled(False)
        self.statusBar().showMessage("正在执行 %s …" % op)

        def work():
            return self.client.call_op(op, args, timeout=180)

        def done(resp):
            self.console_run_btn.setEnabled(True)
            self.console_out.setPlainText(backend.pretty_json(resp))
            ok = bool(isinstance(resp, dict) and resp.get("ok", False))
            self.statusBar().showMessage("%s：%s" % (op, "OK" if ok else "失败"))
            self._refresh_soon(400)

        def failed(msg):
            self.console_run_btn.setEnabled(True)
            self.console_out.setPlainText("执行失败：\n" + msg)
            self.statusBar().showMessage("执行失败：%s" % msg[:160])

        self.run_async(work, done, failed)

    # ---------------------------------------------------------------- bug page
    def _bug_payload(self) -> tuple[str, dict]:
        title = self.bug_title.text().strip() or ("ForgeDock 反馈 " + time.strftime("%Y-%m-%d %H:%M"))
        payload = {
            "action": "create",
            "title": title,
            "description": self.bug_desc.toPlainText().strip(),
            "steps": [s.strip() for s in self.bug_steps.toPlainText().splitlines() if s.strip()],
            "expected": self.bug_expected.text().strip(),
            "actual": self.bug_actual.text().strip(),
            "severity": self.bug_severity.currentText(),
            "component": "core",
            "op": self.bug_op.text().strip(),
            "errorCode": self.bug_code.text().strip(),
            "errorMessage": self.bug_msg.text().strip(),
            "reporterEmail": self.bug_email.text().strip(),
            "includeLogs": self.bug_include_logs.isChecked(),
            "logLines": int(self.bug_log_lines.value()),
            "includeHealth": self.bug_include_health.isChecked(),
            "openMail": False,
        }
        return title, payload

    def _toggle_bug_advanced(self, checked):
        if hasattr(self, "bug_adv_panel"):
            self.bug_adv_panel.setVisible(bool(checked))

    def _update_bug_send_state(self, *_):
        if not hasattr(self, "bug_send_btn"):
            return
        busy = bool(getattr(self, "_bug_report_busy", False))
        self.bug_send_btn.setEnabled(bool(self.bug_privacy_ack.isChecked()) and not busy)

    def on_generate_bug(self):
        self._start_bug_report(send=False)

    def on_send_bug(self):
        if not self.bug_privacy_ack.isChecked():
            QMessageBox.information(self, "需要确认隐私提示", "请先勾选“我已确认以上内容可以发送”。")
            return
        reporter = self.bug_email.text().strip()
        if not reporter or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", reporter):
            QMessageBox.information(self, "需要填写反馈人邮箱", "发送前请填写有效的反馈人邮箱，方便收件人回复你。")
            self.bug_email.setFocus()
            return
        self._start_bug_report(send=True)

    def _start_bug_report(self, send: bool = False):
        if getattr(self, "_bug_report_busy", False):
            return
        title, payload = self._bug_payload()
        reporter_email = payload.get("reporterEmail") or ""
        self._bug_report_busy = True
        self.bug_submit_btn.setEnabled(False)
        self.bug_submit_btn.setText("正在生成…")
        self._update_bug_send_state()
        self.statusBar().showMessage("正在生成并一键发送 Bug 报告…" if send else "正在生成 Bug 报告…")

        def work():
            data = backend.generate_bug_report(payload)
            if send:
                try:
                    data["relay"] = backend.send_bug_via_relay(data.get("dir", ""), reporter_email)
                except Exception as exc:
                    data["relay"] = {"ok": False, "error": str(exc)}
            return data

        def done(data):
            self._bug_report_busy = False
            self.bug_submit_btn.setEnabled(True)
            self.bug_submit_btn.setText("预览")
            self._update_bug_send_state()
            self._last_bug_info = data or {}
            mail = data.get("mail") or {}
            files = data.get("files") or {}
            lines = [
                "Bug ID：%s" % data.get("bugId", "?"),
                "标题：%s" % title,
                "目录：%s" % data.get("dir", "?"),
                "收件人（固定）：%s" % mail.get("to", "?"),
                "主题：%s" % mail.get("subject", "?"),
                "附件：bundle.zip 保留在本机报告目录（FlowForm 仅发送报告正文）",
                "反馈人邮箱：%s" % (mail.get("reporterEmail") or "未填"),
                "EML：%s" % (data.get("emlPath") or files.get("eml") or "?"),
                "",
                "说明：%s" % data.get("message", ""),
            ]
            if send:
                relay = data.get("relay") or {}
                if relay.get("ok"):
                    response_note = relay.get("message") or ""
                    lines.extend([
                        "",
                        "发送结果：已提交一键发送（FlowForm 中转）",
                        "收件人：%s" % relay.get("to", mail.get("to", "?")),
                    ])
                    if response_note:
                        lines.append("服务回执：%s" % response_note)
                    lines.append("提示：请到收件邮箱查收（含垃圾箱）；报告正文已直接写入邮件。")
                    self.bug_privacy_ack.setChecked(False)
                    self.bug_result.setPlainText("\n".join(lines))
                    self.statusBar().showMessage("Bug 报告已提交发送：%s" % data.get("bugId", "?"))
                    note = ("已通过表单中转发送到：%s\n\nBug ID：%s\n正文已写入邮件，请到收件邮箱查收（含垃圾箱）。"
                            % (relay.get("to", mail.get("to", "?")), data.get("bugId", "?")))
                    if response_note:
                        note += "\n\n服务回执：" + response_note
                    QMessageBox.information(self, "报告已提交发送", note)
                else:
                    err = relay.get("error") or "未知错误"
                    lines.extend([
                        "",
                        "发送结果：失败",
                        "错误：%s" % err,
                        "报告已生成并保留；检查网络后可再次点击“发送报告”。",
                    ])
                    self.bug_result.setPlainText("\n".join(lines))
                    self.statusBar().showMessage("报告已生成，一键发送失败：%s" % err[:120])
                    QMessageBox.warning(
                        self, "一键发送失败",
                        "报告已生成，但发送到 %s 失败：\n\n%s\n\n请检查网络后重试。"
                        % (mail.get("to", "?"), err))
            else:
                self.bug_result.setPlainText("\n".join(lines))
                self.statusBar().showMessage("已生成 Bug 报告：%s" % data.get("bugId", "?"))
            self.refresh_bug_history()

        def failed(msg):
            self._bug_report_busy = False
            self.bug_submit_btn.setEnabled(True)
            self.bug_submit_btn.setText("预览")
            self._update_bug_send_state()
            self.statusBar().showMessage("生成 Bug 报告失败：%s" % msg[:160])
            QMessageBox.warning(self, "生成 Bug 报告失败", msg)

        self.run_async(work, done, failed)

    def refresh_bug_history(self):
        self.bug_history.blockSignals(True)
        self.bug_history.clear()
        for b in backend.list_bugs():
            when = str(b.get("createdAt") or "")[:19].replace("T", " ")
            item = QListWidgetItem("%s  %s\n%s" % (when, b.get("bugId"), b.get("title")))
            item.setData(Qt.UserRole, b)
            self.bug_history.addItem(item)
        self.bug_history.blockSignals(False)
        if self.bug_history.count():
            self.bug_history.setCurrentRow(0)
        else:
            self._selected_bug = None

    def on_bug_history_selected(self):
        item = self.bug_history.currentItem()
        self._selected_bug = item.data(Qt.UserRole) if item else None

    def _bug_info_for(self, selected: bool = False) -> dict | None:
        if selected:
            return self._selected_bug
        return self._last_bug_info

    def open_bug_file(self, kind: str, selected: bool = False):
        info = self._bug_info_for(selected)
        if not info:
            QMessageBox.information(self, "Bug 报告", "还没有选中的报告。")
            return
        if kind == "eml":
            path = info.get("emlPath") or (info.get("files") or {}).get("eml")
        else:
            path = info.get("dir")
        if not path:
            QMessageBox.warning(self, "Bug 报告", "报告缺少路径信息")
            return
        self._open_path(str(path))

    def copy_bug_summary(self):
        info = self._last_bug_info
        if not info:
            QMessageBox.information(self, "Bug 报告", "还没有可复制的报告摘要。")
            return
        mail = info.get("mail") or {}
        text = "Bug ID: %s\n目录: %s\nEML: %s\n收件人: %s" % (
            info.get("bugId", "?"), info.get("dir", "?"),
            info.get("emlPath") or (info.get("files") or {}).get("eml") or "?",
            mail.get("to", "?"))
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage("已复制 Bug 报告摘要")

    # ---------------------------------------------------------------- settings
    def _refresh_settings_view(self, cfg: dict):
        if not cfg:
            return
        self._settings_cache = cfg
        sw_progid = str(cfg.get("swProgid") or "")
        expected_progid = str(cfg.get("swProgidExpected") or "")
        sw_progid_mismatch = bool(
            cfg.get("swProgidExplicit")
            and expected_progid
            and sw_progid.lower() != expected_progid.lower())
        for key, lbl in self.env_labels.items():
            val = cfg.get(key, "")
            if key == "port":
                val = str(val) if val else "自动（读 .bridge-port / 47901+）"
            if key == "skillDir":
                rows = [s for s in (cfg.get("skillAgents") or []) if s.get("dir")]
                if rows:
                    val = "\n".join("%s：%s" % (s.get("label") or s.get("id") or "Agent", s.get("dir")) for s in rows)
            if key == "swProgid":
                if sw_progid_mismatch:
                    val = "%s  提示：建议 %s" % (sw_progid or "（未配置）", expected_progid)
                    lbl.setStyleSheet("color: %s;" % theme.COLORS["warn"])
                else:
                    lbl.setStyleSheet("")
            lbl.setText(str(val) if val else "（未配置）")
        skills = cfg.get("skillAgents") or []
        installed_n = sum(1 for s in skills if s.get("installed"))
        if skills:
            skill_ok = installed_n == len(skills)
            self.skill_pill.setText("已安装 %d/%d" % (installed_n, len(skills)))
        else:
            skill_ok = bool(cfg.get("skillInstalled"))
            self.skill_pill.setText("已安装" if skill_ok else "未安装")
        self.skill_pill.setStyleSheet(
            "background: %s; color: #0B1220;" % (theme.COLORS["ok"] if skill_ok else theme.COLORS["warn"]))
        skill_lines = ["技能目录（reload 后自动同步：%s）：" % ("开" if cfg.get("skillAutoSync") else "关")]
        for s in skills or [{"label": "豆包", "dir": cfg.get("skillDir"), "installed": cfg.get("skillInstalled")}]:
            skill_lines.append("  %s：%s · %s" % (
                s.get("label") or s.get("id") or "Agent",
                "已安装" if s.get("installed") else "未安装", s.get("dir") or ""))
        skill_lines.append("MCP 脚本：%s" % cfg.get("mcpScript"))
        self.agent_path_label.setText("\n".join(skill_lines))
        snap = getattr(self, "_last_agent_snapshot", None) or {}
        agent_for_cfg = str(snap.get("primaryAgent") or "").strip().lower()
        mcp_text = backend.mcp_config_text(agent_for_cfg)
        if self.mcp_text.toPlainText() != mcp_text:
            self.mcp_text.setPlainText(mcp_text)
        if hasattr(self, "bug_intro_label"):
            self.bug_intro_label.setText(
                "只填标题、现象和邮箱即可发送。收件人：%s" % (cfg.get("bugMailTo") or "—"))
        default_update = (
            "ForgeDock %s（MVP） · SW Forge %s\n"
            "更新源：GitHub Releases · %s\n"
            "状态：点击“检查更新”读取最新 Release；“打开发布页”打开仓库 Release 页面。"
            "仓库内容下载与保存路径请在「开始」页操作。"
            % (backend.LAUNCHER_VERSION, cfg.get("repoVersion") or backend.app_version(), backend.GITHUB_REPO))
        self.update_label.setText(self._update_status_override or default_update)
        self._refresh_download_path_label()
        self._render_github_auth_card()


def single_instance_guard(app) -> QLocalServer | None:
    name = "ForgeDock_sw_forge_v1"
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(150):
        try:
            sock.write(b"show")
            sock.flush()
            sock.waitForBytesWritten(200)
            sock.disconnectFromServer()
        except Exception:  # noqa: BLE001
            pass
        return None
    QLocalServer.removeServer(name)
    server = QLocalServer()
    if not server.listen(name):
        return None
    app._forge_dock_server = server
    return server


def run_selftest_cli() -> int:
    cfg = backend.settings()
    client = backend.BridgeClient()
    h = client.health(timeout=1.0)
    try:
        mon = log_monitor.LogMonitor(cfg.get("logs"))
        mon_result = mon.poll(initial=True)
        monitor_info = {
            "logsDir": mon_result.get("logsDir"),
            "events": len(mon_result.get("initialEvents") or []),
            "counts": mon_result.get("counts"),
            "sources": {
                k: bool(v.get("exists")) for k, v in (mon_result.get("sources") or {}).items()
            },
            "health": mon_result.get("health"),
        }
    except Exception as exc:  # noqa: BLE001
        monitor_info = {"error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        tree = skilltree.load_tree_data_live(backend.REPO_ROOT)
        tree_info = {
            "version": tree["version"],
            "updated": tree["updated"],
            "packages": tree["counts"]["packages"],
            "tools": tree["counts"]["tools"],
            "ops": tree["counts"]["ops"],
            "opOnly": tree["counts"]["opOnly"],
            "mcp": tree["counts"]["mcp"],
        }
    except Exception as exc:  # noqa: BLE001
        tree_info = {"error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        local_scan = devscan.scan_local(backend.REPO_ROOT)
        dev_info = {
            "ok": bool(local_scan.get("ok")),
            "tools": (local_scan.get("counts") or {}).get("tools"),
            "ops": (local_scan.get("counts") or {}).get("ops"),
            "error": local_scan.get("error"),
        }
    except Exception as exc:  # noqa: BLE001
        dev_info = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        gh_status = github_auth.auth_status(
            github_auth.session_path(cfg.get("work") or ""),
            cfg.get("githubClientId") or "")
    except Exception as exc:  # noqa: BLE001
        gh_status = {"error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        agent_info = backend.agent_snapshot()
    except Exception as exc:  # noqa: BLE001
        agent_info = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    out = {
        "launcherVersion": backend.LAUNCHER_VERSION,
        "repoRoot": str(backend.REPO_ROOT),
        "repoVersion": backend.app_version(),
        "configPath": cfg["configPath"],
        "bridgeOnline": bool(h),
        "bridgePort": client.port,
        "opCount": (h or {}).get("opCount"),
        "solidworksRunning": backend.solidworks_running(),
        "skillInstalled": cfg["skillInstalled"],
        "contractOps": len(backend.contract_ops()),
        "recentFailures": len(backend.recent_failures(5)),
        "bugs": len(backend.list_bugs()),
        "downloadPath": {
            "default": str(backend.default_download_dir()),
            "targetName": backend.DEFAULT_DOWNLOAD_REPO_NAME,
            "url": backend.REPO_ARCHIVE_URL,
        },
        "logMonitor": monitor_info,
        "skillTree": tree_info,
        "devLocalScan": dev_info,
        "githubAuth": gh_status,
        "agentSnapshot": agent_info,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main():
    if "--selftest" in sys.argv:
        raise SystemExit(run_selftest_cli())
    page = 0
    tree_view = ""
    for i, arg in enumerate(sys.argv):
        if arg == "--page" and i + 1 < len(sys.argv):
            mapping = {"start": 0, "overview": 0, "bug": 1, "logs": 2, "agents": 3, "agent": 3,
                   "tree": 4, "progress": 4, "skilltree": 4, "settings": 5,
                   "dev": 6, "developer": 6}
            page = mapping.get(sys.argv[i + 1].lower(), 0)
        elif arg == "--tree-view" and i + 1 < len(sys.argv):
            tree_view = sys.argv[i + 1].lower()
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("ForgeDock")
    app.setApplicationDisplayName("ForgeDock · 锻坞")
    app.setOrganizationName("SW Forge")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    app.setStyleSheet(theme.QSS)
    app_icon = _load_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    server = single_instance_guard(app)
    if server is None:
        return 0
    win = ForgeDockWindow()
    if tree_view in ("arch", "packages") and hasattr(win, "tree_view_combo"):
        _idx = win.tree_view_combo.findData(tree_view)
        if _idx >= 0 and _idx != win.tree_view_combo.currentIndex():
            win.tree_view_combo.blockSignals(True)
            win.tree_view_combo.setCurrentIndex(_idx)
            win.tree_view_combo.blockSignals(False)
        if hasattr(win, "_apply_tree_view_chrome"):
            win._apply_tree_view_chrome()
        if hasattr(win, "_load_tree_data_contract"):
            win._load_tree_data_contract()
    if page:
        win.switch_page(page)
    win.show()

    if server is not None and hasattr(server, "newConnection"):
        def on_new_connection():
            while server.hasPendingConnections():
                conn = server.nextPendingConnection()
                if not conn:
                    break
                try:
                    conn.waitForReadyRead(80)
                    conn.readAll()
                except Exception:  # noqa: BLE001
                    pass
                win.show_from_tray()
                try:
                    conn.write(b"ok")
                    conn.flush()
                except Exception:  # noqa: BLE001
                    pass
                conn.disconnectFromServer()
        server.newConnection.connect(on_new_connection)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
