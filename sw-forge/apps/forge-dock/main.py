# -*- coding: utf-8 -*-
"""ForgeDock · 锻坞 —— SW Forge 桌面旁路辅助工具。

启动：pythonw.exe main.py
功能：概览状态、实时日志监控、Bug 上报包、Agent/MCP 接入信息、开发进度、开发者模式与托盘常驻。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from html import escape as html_escape
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QThreadPool, QRunnable, QObject, Signal, Slot, QSize
from PySide6.QtGui import QIcon, QPixmap, QFont, QColor, QDesktopServices, QAction
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QGridLayout, QFormLayout, QStackedWidget, QScrollArea, QLineEdit,
    QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QCheckBox, QListWidget,
    QListWidgetItem, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QMessageBox, QSystemTrayIcon, QMenu, QStatusBar, QDialog, QDialogButtonBox,
    QSizePolicy, QButtonGroup, QInputDialog,
)
from PySide6.QtCore import QUrl

import backend
import devscan
import github_auth
import monitor as log_monitor
import skilltree
import theme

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
    ("概览", "桥、SolidWorks、Agent 接入状态与最近状态"),
    ("Bug 上报", "生成脱敏报告包，一键发送到固定收件人"),
    ("日志监控", "实时监控 SW 桥、SolidWorks 与 Agent MCP 日志"),
    ("开发进度", "SW Forge 技能树：能力包主干 → 功能分叉 → 技能叶"),
    ("设置与关于", "环境路径、Agent 接入、版本与更新"),
]
DEV_PAGE_META = ("开发者", "本地工具实时扫描、云端仓库对比与未上传标记")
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
            self.signals.error.emit("%s: %s" % (type(exc).__name__, exc))
        else:
            self.signals.done.emit(result)
        finally:
            self.signals.finished.emit()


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
        self._log_events: list[dict] = []
        self._selected_log_event = None
        self._checked_log_seqs: set = set()
        self._read_log_keys: dict = {}
        self._cleared_log_keys: dict = {}
        self._load_log_state()
        self._last_alert_event = None
        self._unread_alerts = 0
        self._last_monitor_result = {}
        self._update_status_override = ""
        self._latest_release_url = backend.RELEASES_URL
        self._dev_mode = False
        self._github_client_id_saved = ""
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
        self._build_ui()
        self._build_tray()
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.refresh_all)
        self._timer.start()
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(1000)
        self._monitor_timer.timeout.connect(self.poll_monitor)
        self._monitor_timer.start()
        self._dev_timer = QTimer(self)
        self._dev_timer.setInterval(1000)
        self._dev_timer.timeout.connect(self._poll_dev_changes)
        self._apply_dev_mode_visibility()
        self._refresh_settings_view(self._settings_cache)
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
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_sidebar())

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(22, 18, 22, 8)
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
        header.addStretch(1)
        self.refresh_btn = _button("刷新状态", ghost=True, tip="重新读取桥、SolidWorks、日志与 Bug 报告；开发者模式下同时刷新云端仓库")
        self.refresh_btn.clicked.connect(self.on_manual_refresh)
        header.addWidget(self.refresh_btn)
        rv.addLayout(header)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_overview_page())
        self.stack.addWidget(self._build_bug_page())
        self.stack.addWidget(self._build_logs_page())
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

    def _build_sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(216)
        layout = QVBoxLayout(side)
        layout.setContentsMargins(16, 18, 16, 14)
        layout.setSpacing(8)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        logo = QLabel()
        pix = QPixmap(str(PNG_PATH)) if PNG_PATH.is_file() else QPixmap()
        if not pix.isNull():
            logo.setPixmap(pix.scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation))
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
        layout.addLayout(brand)
        layout.addSpacing(14)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []
        for i, (name, _) in enumerate(PAGE_META):
            btn = QPushButton("  " + name)
            btn.setObjectName("nav")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(38)
            btn.clicked.connect(lambda checked=False, idx=i: self.switch_page(idx))
            self.nav_group.addButton(btn, i)
            self.nav_buttons.append(btn)
            layout.addWidget(btn)
        self.nav_buttons[0].setChecked(True)
        self.dev_nav_btn = QPushButton("  开发者")
        self.dev_nav_btn.setObjectName("nav")
        self.dev_nav_btn.setCheckable(True)
        self.dev_nav_btn.setCursor(Qt.PointingHandCursor)
        self.dev_nav_btn.setMinimumHeight(38)
        self.dev_nav_btn.setToolTip("本地工具实时扫描、云端仓库对比与未上传标记")
        self.dev_nav_btn.clicked.connect(lambda checked=False: self.switch_page(len(PAGE_META)))
        self.nav_group.addButton(self.dev_nav_btn, len(PAGE_META))
        self.nav_buttons.append(self.dev_nav_btn)
        settings_btn = self.nav_buttons[len(PAGE_META) - 1]
        layout.insertWidget(layout.indexOf(settings_btn), self.dev_nav_btn)
        self.dev_nav_btn.hide()
        self.log_nav_btn = self.nav_buttons[2]
        layout.addStretch(1)

        footer = QFrame()
        footer.setObjectName("sidebarFooter")
        fv = QVBoxLayout(footer)
        fv.setContentsMargins(12, 10, 12, 10)
        fv.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.side_dot = QLabel("●")
        self.side_dot.setStyleSheet("color: #8EA3C2; font-size: 11px;")
        row.addWidget(self.side_dot)
        self.side_bridge = QLabel("桥：检测中")
        self.side_bridge.setStyleSheet("font-size: 12px; font-weight: 600;")
        row.addWidget(self.side_bridge)
        row.addStretch(1)
        fv.addLayout(row)
        ver = QLabel("ForgeDock %s\nSW Forge %s" % (backend.LAUNCHER_VERSION, backend.app_version()))
        ver.setObjectName("brandSub")
        fv.addWidget(ver)
        layout.addWidget(footer)
        return side

    def _build_overview_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        stats = QGridLayout()
        stats.setHorizontalSpacing(12)
        stats.setVerticalSpacing(12)
        self.card_bridge = StatCard("本地桥", theme.COLORS["accent2"])
        self.card_sw = StatCard("SolidWorks", theme.COLORS["accent"])
        self.card_agent = StatCard("Agent 接入", theme.COLORS["purple"])
        self.card_bug = StatCard("Bug 报告", theme.COLORS["ok"])
        for i, card in enumerate((self.card_bridge, self.card_sw, self.card_agent, self.card_bug)):
            stats.addWidget(card, 0, i)
            stats.setColumnStretch(i, 1)
        layout.addLayout(stats)

        lower = QHBoxLayout()
        lower.setSpacing(12)
        fail_card = QFrame()
        fail_card.setObjectName("card")
        fv = QVBoxLayout(fail_card)
        fv.setContentsMargins(16, 12, 16, 12)
        fv.setSpacing(8)
        fh = QHBoxLayout()
        fh.addWidget(_section_title("最近失败 op"))
        fh.addStretch(1)
        fhint = _muted("读 work/logs/run-*.jsonl 最近 5 个 run")
        fh.addWidget(fhint)
        fv.addLayout(fh)
        self.fail_table = QTableWidget(0, 4)
        self.fail_table.setHorizontalHeaderLabels(["时间", "op", "错误码", "信息"])
        self.fail_table.verticalHeader().setVisible(False)
        self.fail_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.fail_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.fail_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.fail_table.setAlternatingRowColors(True)
        self.fail_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.fail_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.fail_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.fail_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.fail_table.setMinimumHeight(220)
        self.fail_table.itemSelectionChanged.connect(self.on_failure_selected)
        self.fail_table.cellDoubleClicked.connect(lambda *_: self.on_use_failure())
        fv.addWidget(self.fail_table, 1)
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
        layout.addLayout(lower, 1)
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
            "报告经 FlowForm 发给固定收件人；含脱敏日志，仍可能带文档名、特征名等业务信息。"))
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

    def _build_logs_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(_section_title("实时日志监控"))
        self.log_summary = _muted("等待监控…")
        head.addWidget(self.log_summary)
        head.addStretch(1)
        self.log_follow = QCheckBox("跟随最新")
        self.log_follow.setChecked(True)
        self.log_follow.toggled.connect(lambda checked: self._render_log_table() if checked else None)
        head.addWidget(self.log_follow)
        layout.addLayout(head)
        layout.addWidget(_muted(
            "只读增量监控：SW 桥事件、op 流水账、SolidWorks stderr、Agent MCP 日志；"
            "仅新产生的错误/警告触发托盘告警，客户端不会自动重启桥或操作 SW。"))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.log_source = QComboBox()
        self.log_source.addItem("全部来源", "all")
        for key in ("sw_event", "sw_op", "sw_stderr", "agent"):
            self.log_source.addItem(log_monitor.SOURCE_LABELS[key], key)
        self.log_source.currentIndexChanged.connect(self._render_log_table)
        controls.addWidget(self.log_source)

        self.log_level = QComboBox()
        self.log_level.addItem("全部级别", "all")
        self.log_level.addItem("错误", "error")
        self.log_level.addItem("警告", "warn")
        self.log_level.addItem("信息", "info")
        self.log_level.currentIndexChanged.connect(self._render_log_table)
        controls.addWidget(self.log_level)

        self.log_only_abnormal = QCheckBox("只看异常")
        self.log_only_abnormal.toggled.connect(self._render_log_table)
        controls.addWidget(self.log_only_abnormal)

        self.log_multi = QCheckBox("多选")
        self.log_multi.setToolTip("显示复选框，可勾选多条异常合并生成一份 Bug 报告")
        self.log_multi.toggled.connect(self.on_log_multi_toggled)
        controls.addWidget(self.log_multi)

        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("搜索 op / 错误码 / 内容…")
        self.log_search.textChanged.connect(self._render_log_table)
        controls.addWidget(self.log_search, 1)

        clear_btn = _button("清空视图", ghost=True)
        clear_btn.clicked.connect(self.on_clear_log_view)
        controls.addWidget(clear_btn)
        open_dir_btn = _button("打开日志目录", ghost=True)
        open_dir_btn.clicked.connect(lambda: self._open_path(self._settings_cache.get("logs", "")))
        controls.addWidget(open_dir_btn)
        layout.addLayout(controls)

        self.log_table = QTableWidget(0, 5)
        self.log_table.setHorizontalHeaderLabels(["选", "时间", "级别", "来源", "事件"])
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.log_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.log_table.setAlternatingRowColors(True)
        self.log_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.log_table.setColumnWidth(0, 36)
        self.log_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.log_table.setColumnHidden(0, True)
        self.log_table.itemSelectionChanged.connect(self.on_log_selected)
        self.log_table.itemChanged.connect(self.on_log_item_changed)
        layout.addWidget(self.log_table, 1)

        detail_card = QFrame()
        detail_card.setObjectName("card")
        dv = QVBoxLayout(detail_card)
        dv.setContentsMargins(12, 10, 12, 10)
        dv.setSpacing(8)
        self.log_detail = QPlainTextEdit()
        self.log_detail.setObjectName("consoleOut")
        self.log_detail.setReadOnly(True)
        self.log_detail.setPlaceholderText("选中一条日志查看详情；多选后可勾选多条合并发送")
        self.log_detail.setFixedHeight(100)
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
        self.tree_search = QLineEdit()
        self.tree_search.setPlaceholderText("搜索技能名 / op / 说明…")
        self.tree_search.setFixedWidth(250)
        row1.addWidget(self.tree_search)
        self.tree_pkg_combo = QComboBox()
        self.tree_pkg_combo.setFixedWidth(196)
        row1.addWidget(self.tree_pkg_combo)
        self.tree_only_risk = QCheckBox("只看 beta / op-only / 封存")
        row1.addWidget(self.tree_only_risk)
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
        legend = QLabel(
            "<span style='color:#42D392'>●</span> stable　"
            "<span style='color:#FF9E3D'>●</span> beta　"
            "<span style='color:#5AA7FF'>●</span> op-only　"
            "<span style='color:#8EA3C2'>●</span> experimental / 封存　"
            "<span style='color:#A78BFA'>●</span> MCP"
        )
        legend.setStyleSheet("font-size: 11px; color: #B9C8DF;")
        row2.addWidget(legend)
        row2.addStretch(1)
        tv.addLayout(row2)
        layout.addWidget(toolbar)

        self.tree_scroll = QScrollArea()
        self.tree_scroll.setWidgetResizable(True)
        self.tree_scroll.setFrameShape(QFrame.NoFrame)
        self.tree_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree_scroll.setStyleSheet(
            "QScrollArea { background: #0B1220; border: 1px solid #23324D; border-radius: 12px; }"
        )
        self.tree_canvas = skilltree.SkillTreeCanvas()
        self.tree_scroll.setWidget(self.tree_canvas)
        layout.addWidget(self.tree_scroll, 1)

        detail_card = QFrame()
        detail_card.setObjectName("card")
        detail_card.setMinimumHeight(56)
        detail_card.setMaximumHeight(64)
        dv = QVBoxLayout(detail_card)
        dv.setContentsMargins(14, 8, 14, 8)
        self.tree_detail = QLabel("")
        self.tree_detail.setTextFormat(Qt.RichText)
        self.tree_detail.setWordWrap(True)
        self.tree_detail.setStyleSheet("font-size: 12px; color: #C9D6E8;")
        dv.addWidget(self.tree_detail)
        layout.addWidget(detail_card)

        self.tree_search.textChanged.connect(self._on_tree_search_changed)
        self.tree_only_risk.toggled.connect(self._on_tree_risk_toggled)
        self.tree_pkg_combo.currentIndexChanged.connect(self._on_tree_pkg_changed)
        self.tree_expand_btn.clicked.connect(lambda: self.tree_canvas.set_collapsed_all(False))
        self.tree_collapse_btn.clicked.connect(lambda: self.tree_canvas.set_collapsed_all(True))
        self.tree_reload_btn.clicked.connect(self._reload_tree_data)
        self.tree_canvas.detailChanged.connect(self._on_tree_detail)

        self._tree_data = None
        self._reload_tree_data()
        return page

    def _reload_tree_data(self):
        try:
            data = skilltree.load_tree_data(
                backend.REPO_ROOT / "contract.json", backend.REPO_ROOT / "package.json")
        except Exception as exc:  # noqa: BLE001
            self._tree_data = None
            self.tree_canvas.set_data(None)
            self.tree_detail.setText(
                "<span style='color:#FF5C6C'>读取 contract.json 失败：%s</span>" % html_escape(str(exc)))
            return
        self._tree_data = data
        combo = self.tree_pkg_combo
        previous = combo.currentData() or "all"
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("全部能力包 · %d" % data["counts"]["leaves"], "all")
        for pkg in data["packages"]:
            combo.addItem("%s · %s (%d)" % (pkg["label"], pkg["badge"], pkg["counts"]["total"]), pkg["key"])
        idx = combo.findData(previous)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        self.tree_canvas.set_query(self.tree_search.text())
        self.tree_canvas.set_only_risk(self.tree_only_risk.isChecked())
        self.tree_canvas.set_package_filter(combo.currentData() or "all")
        self.tree_canvas.set_data(data)
        self._on_tree_detail(None)

    def _on_tree_search_changed(self, text: str):
        self.tree_canvas.set_query(text)

    def _on_tree_risk_toggled(self, checked: bool):
        self.tree_canvas.set_only_risk(checked)

    def _on_tree_pkg_changed(self, _index: int):
        self.tree_canvas.set_package_filter(self.tree_pkg_combo.currentData() or "all")

    def _on_tree_detail(self, leaf):
        if not leaf:
            mcp = " / ".join((self._tree_data or {}).get("mcpTools") or [])
            suffix = ("　MCP 发现入口：" + html_escape(mcp) + "（不计入技能叶）") if mcp else ""
            self.tree_detail.setText(
                "悬停或点击技能叶查看 op、形态、等级与说明；点击能力包标题可折叠。" + suffix)
            return
        badge = leaf.get("package", "")
        if self._tree_data:
            for pkg in self._tree_data["packages"]:
                if pkg["key"] == leaf.get("package"):
                    badge = pkg["badge"]
                    break
        doc = " ".join((leaf.get("doc") or "").split())
        if len(doc) > 130:
            doc = doc[:129] + "…"
        form = "注册工具" if leaf.get("registered") else "op-only"
        st = skilltree.LEAF_STYLES.get(leaf.get("status"), skilltree.LEAF_STYLES["stable"])
        self.tree_detail.setText(
            "<b style='color:#FFFFFF;font-size:13px'>%s</b>"
            "　<span style='color:#8EA3C2'>op</span> <span style='font-family:Consolas'>%s</span>"
            "　<span style='color:#8EA3C2'>形态</span> %s"
            "　<span style='color:#8EA3C2'>等级</span> <span style='color:%s'>%s</span>"
            "　<span style='color:#8EA3C2'>%s / %s</span><br>"
            "<span style='color:#B9C8DF'>%s</span>" % (
                html_escape(leaf.get("name", "")), html_escape(leaf.get("op", "")),
                html_escape(form), st["dot"], html_escape(leaf.get("level", "")),
                html_escape(badge), html_escape(leaf.get("branch", "")),
                html_escape(doc or "—"),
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
            "免费版无需登录；这里先接入 GitHub 身份登录，后续再把它作为开发者模式的前置身份校验。"
            "登录后本机会加密缓存身份，GitHub 网络波动时继续显示已登录，不会每次启动都重新登录。"))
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
            "开启后左侧显示「开发者」页：实时扫描本地 sw-forge 代码中的工具/op 数量，"
            "与云端 origin/main 对比，并标记未上传或本地有改动的项。只读，不会自动推送或修改仓库。"))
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
            ("python", "Python"), ("swExe", "SolidWorks"), ("port", "桥端口"),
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
        for text, key in [("打开配置目录", "config"), ("打开工作目录", "work"), ("打开程序目录", "home")]:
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
        sync_btn = _button("同步技能到豆包目录")
        sync_btn.clicked.connect(self.on_sync_skill)
        open_skill_btn = _button("打开技能目录", ghost=True)
        open_skill_btn.clicked.connect(lambda: self._open_path(self._settings_cache.get("skillDir", "")))
        ab.addWidget(copy_mcp_btn)
        ab.addWidget(sync_btn)
        ab.addWidget(open_skill_btn)
        ab.addStretch(1)
        av.addLayout(ab)
        av.addWidget(_muted("这里只负责 MCP / skill 接入管理；内嵌 AI 对话窗口暂不在 MVP 范围。"))
        cv.addWidget(agent_card)

        update_card = QFrame()
        update_card.setObjectName("card")
        uv = QVBoxLayout(update_card)
        uv.setContentsMargins(16, 14, 16, 14)
        uv.setSpacing(8)
        uv.addWidget(_section_title("更新与下载"))
        self.update_label = QLabel("—")
        self.update_label.setWordWrap(True)
        self.update_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        uv.addWidget(self.update_label)
        ub = QHBoxLayout()
        self.update_check_btn = _button("检查更新", ghost=True)
        self.update_check_btn.clicked.connect(self.on_check_update)
        self.open_releases_btn = _button("打开发布页 / 下载", primary=True)
        self.open_releases_btn.clicked.connect(self.on_open_releases)
        open_repo_btn = _button("打开本地仓库目录", ghost=True)
        open_repo_btn.clicked.connect(lambda: self._open_path(str(backend.REPO_ROOT)))
        ub.addWidget(self.update_check_btn)
        ub.addWidget(self.open_releases_btn)
        ub.addWidget(open_repo_btn)
        ub.addStretch(1)
        uv.addLayout(ub)
        uv.addWidget(_muted("下载与版本发布统一走 GitHub Releases（%s）；检查更新只读取最新 Release 标签，"
                            "下载按钮打开 Release 页面，不在程序内覆盖安装。" % backend.GITHUB_REPO))
        cv.addWidget(update_card)

        about_card = QFrame()
        about_card.setObjectName("card")
        bv = QVBoxLayout(about_card)
        bv.setContentsMargins(16, 14, 16, 14)
        bv.setSpacing(8)
        bv.addWidget(_section_title("关于 ForgeDock"))
        bv.addWidget(_muted(
            "ForgeDock（锻坞）· SW Forge 旁路辅助工具：只做监听、更新检查与 Bug 上报，"
            "不是建模必选组件。关闭窗口会收起到系统托盘，右键托盘图标可重新显示或退出。"))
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
            "只读扫描：本地直接读取 packages/** 与 scripts/contract.py；云端通过 git fetch + "
            "git archive 读取 origin/main，不 checkout、不修改文件、不自动推送。"))
        cv.addWidget(status_card)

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
        self.dev_table_hint = _muted("开启开发者模式后自动扫描本地工具并对比云端仓库。")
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
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        self.page_title.setText(meta[0])
        self.page_sub.setText(meta[1])
        if index == 1:
            self.refresh_bug_history()
        elif index == 2:
            self._mark_alerts_read()
            self._render_log_table()
        elif index == 3:
            self._reload_tree_data()
        elif index == 4:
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
        event.accept()
        if not self.tray:
            QApplication.instance().quit()

    def quit_app(self):
        self._really_quit = True
        if self.tray:
            self.tray.hide()
        QApplication.instance().quit()

    # ---------------------------------------------------------------- state polling
    def _collect_state(self):
        client = backend.BridgeClient()
        health = client.health(timeout=0.8)
        return {
            "health": health,
            "port": client.port,
            "sw": backend.solidworks_running(),
            "bugs": backend.list_bugs(),
            "fails": backend.recent_failures(12),
            "settings": backend.settings(),
        }

    def refresh_all(self):
        if self._polling:
            return
        self._polling = True
        self.refresh_btn.setEnabled(False)
        self.run_async(self._collect_state, self._apply_state, self._on_poll_error, self._end_poll)

    def _end_poll(self):
        self._polling = False
        self.refresh_btn.setEnabled(True)

    def _on_poll_error(self, message: str):
        self.statusBar().showMessage("刷新失败：%s" % message[:160])

    def _refresh_soon(self, ms: int = 600):
        QTimer.singleShot(ms, self.refresh_all)

    def on_manual_refresh(self):
        self.refresh_all()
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
        except Exception:  # noqa: BLE001
            self._dev_mode = False
            self._github_client_id_saved = ""

    def _save_ui_state(self):
        try:
            path = self._ui_state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "devMode": bool(self._dev_mode)}
            if getattr(self, "_github_client_id_saved", ""):
                payload["githubClientId"] = str(self._github_client_id_saved).strip()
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
            self._dev_pending_at = None
            if self.stack.currentIndex() == len(PAGE_META):
                self.switch_page(len(PAGE_META) - 1)
            self.statusBar().showMessage("开发者模式已关闭")

    def _start_dev_scans(self):
        if not self._dev_mode:
            return
        if hasattr(self, "_dev_timer") and not self._dev_timer.isActive():
            self._dev_timer.start()
        try:
            self._dev_last_sig = devscan.local_signature(backend.REPO_ROOT)
        except Exception:  # noqa: BLE001
            self._dev_last_sig = None
        self._dev_pending_at = None
        self._scan_dev_local()
        self._refresh_dev_remote()

    def _on_dev_page_shown(self):
        if not self._dev_mode:
            return
        self._render_dev_page()
        if self._dev_local is None and not self._dev_scanning_local:
            self._scan_dev_local()
        if self._dev_remote is None and not self._dev_scanning_remote:
            self._refresh_dev_remote()

    def _poll_dev_changes(self):
        if not self._dev_mode or self._dev_scanning_local:
            return
        try:
            sig = devscan.local_signature(backend.REPO_ROOT)
        except Exception:  # noqa: BLE001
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

    def _apply_state(self, state: dict):
        h = state.get("health")
        cfg = state.get("settings") or {}
        self._settings_cache = cfg
        if h:
            port = h.get("port") or state.get("port") or "?"
            op_count = h.get("opCount", "?")
            pid = h.get("pid", "?")
            self.client.port = int(port) if str(port).isdigit() else self.client.port
            self.card_bridge.set_state("在线", "127.0.0.1:%s · %s ops · PID %s" % (port, op_count, pid), "ok")
            self.side_dot.setStyleSheet("color: %s; font-size: 11px;" % theme.COLORS["ok"])
            self.side_bridge.setText("桥：在线 · %s ops" % op_count)
        else:
            self.client.port = None
            self.card_bridge.set_state("离线", "未检测到本地桥；Dock 只监听状态，不负责拉起", "err")
            self.side_dot.setStyleSheet("color: %s; font-size: 11px;" % theme.COLORS["err"])
            self.side_bridge.setText("桥：离线")

        sw_running = bool(state.get("sw"))
        sw_exe = cfg.get("swExe") or ""
        sw_sub = ("进程运行中 · " + Path(sw_exe).name) if sw_running and sw_exe else (
            "SLDWORKS.exe 运行中" if sw_running else ("已配置 sw_exe" if sw_exe else "未配置 sw_exe"))
        self.card_sw.set_state("运行中" if sw_running else "未启动", sw_sub, "ok" if sw_running else "muted")

        skill_ok = bool(cfg.get("skillInstalled"))
        self.card_agent.set_state("已安装" if skill_ok else "未安装",
                                  "豆包技能目录已同步 · MCP 3 入口" if skill_ok else "可在设置页同步技能",
                                  "ok" if skill_ok else "warn")

        bugs = state.get("bugs") or []
        if bugs:
            latest = bugs[0]
            self.card_bug.set_state("%d 份" % len(bugs),
                                    "%s · %s" % (latest.get("createdAt", "")[:16].replace("T", " "),
                                                 latest.get("title", "（无标题）")[:28]),
                                    "accent")
        else:
            self.card_bug.set_state("0 份", "还没有报告；失败后可一键生成", "muted")

        self._fill_failures(state.get("fails") or [])
        self._refresh_settings_view(cfg)
        self.poll_label.setText("最近刷新 " + time.strftime("%H:%M:%S"))

    # ---------------------------------------------------------------- log monitor
    @staticmethod
    def _log_event_key(ev: dict) -> str:
        """稳定的事件指纹，用于跨重启记住已读/已清除日志。"""
        raw = "\x1f".join([
            str(ev.get("source") or ""),
            str(ev.get("t") or "")[:19],
            str(ev.get("level") or ""),
            str(ev.get("op") or ""),
            str(ev.get("code") or ""),
            str(ev.get("text") or "")[:240],
        ])
        return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:24]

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
        counts = {"error": 0, "warn": 0, "info": 0, "total": len(self._log_events)}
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

    def _on_monitor_error(self, message: str):
        self.statusBar().showMessage("日志监控失败：%s" % message[:140])

    def _on_monitor_result(self, result):
        if not isinstance(result, dict):
            return
        self._last_monitor_result = result
        if result.get("initial") or not self._monitor_ready:
            self._log_events = self._kept_log_events(result.get("initialEvents"))
            self._checked_log_seqs.clear()
            self._selected_log_event = None
            self._monitor_ready = True
            self._render_log_table()
            self._render_overview_logs()
            self._update_log_summary(result)
            return
        new_events = self._kept_log_events(result.get("newEvents"))
        if new_events:
            self._log_events.extend(new_events)
            if len(self._log_events) > 1500:
                self._log_events = self._log_events[-1500:]
            self._render_log_table()
            self._render_overview_logs()
        alerts = self._kept_log_events(result.get("alerts"))
        if alerts:
            self._handle_log_alerts(alerts)
        self._update_log_summary(result)

    def _update_log_summary(self, result: dict | None = None):
        if result is not None:
            self._last_monitor_result = result
        result = self._last_monitor_result or {}
        counts = self._log_counts()
        err = counts["error"]
        warn = counts["warn"]
        info = counts["info"]
        total = counts["total"]
        unread = self._unread_log_count()
        prefix = "" if result.get("logsDirExists", True) else "日志目录不存在 · "
        suffix = " · 未读 %d" % unread if unread else ""
        self.log_summary.setText(prefix + "错误 %d · 警告 %d · 信息 %d · 共 %d 条%s" % (err, warn, info, total, suffix))
        self.overview_log_summary.setText("错误 %d · 警告 %d · 共 %d 条" % (err, warn, total))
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
        text = "  " + PAGE_META[2][0]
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

    def _render_overview_logs(self):
        if not hasattr(self, "overview_log"):
            return
        lines = []
        for ev in self._log_events[-120:]:
            t = str(ev.get("t") or "")
            short_t = t[11:19] if len(t) >= 19 else t
            tag = {"error": "ERR ", "warn": "WARN", "info": "INFO"}.get(ev.get("level"), "INFO")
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
            if only_abnormal and ev.get("level") not in ("error", "warn"):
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

    def _render_log_table(self):
        if not hasattr(self, "log_table") or not hasattr(self, "log_detail"):
            return
        target_seq = self._selected_log_event.get("seq") if self._selected_log_event else None
        multi = bool(self.log_multi.isChecked()) if hasattr(self, "log_multi") else False
        rows = self._filtered_log_events()
        shown = rows[-600:]
        live_seqs = {ev.get("seq") for ev in self._log_events if ev.get("seq") is not None}
        self._checked_log_seqs &= live_seqs
        self.log_table.setUpdatesEnabled(False)
        self.log_table.blockSignals(True)
        self.log_table.setColumnHidden(0, not multi)
        self.log_table.clearContents()
        self.log_table.setRowCount(0)
        target_row = None
        for ev in shown:
            r = self.log_table.rowCount()
            self.log_table.insertRow(r)
            t = str(ev.get("t") or "")
            short_t = t[5:19] if len(t) >= 19 else t
            lvl = ev.get("level") or "info"
            lvl_text = log_monitor.LEVEL_LABELS.get(lvl, lvl)
            is_read = self._log_event_key(ev) in self._read_log_keys
            chk = QTableWidgetItem("")
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            chk.setCheckState(Qt.Checked if ev.get("seq") in self._checked_log_seqs else Qt.Unchecked)
            chk.setToolTip("勾选后可合并生成一份 Bug 报告")
            self.log_table.setItem(r, 0, chk)
            vals = [short_t, lvl_text, str(ev.get("sourceLabel") or ev.get("source") or ""),
                    str(ev.get("text") or "")]
            color = {"error": theme.COLORS["err"], "warn": theme.COLORS["warn"]}.get(lvl)
            for c, text in enumerate(vals, 1):
                item = QTableWidgetItem(text)
                if c == 1:
                    item.setData(Qt.UserRole, ev)
                if is_read:
                    item.setForeground(QColor("#5F718F"))
                elif color and c in (1, 2):
                    item.setForeground(QColor(color))
                if lvl in ("error", "warn") and not is_read:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                state_tip = "已读（可点“清除已读”移除）" if is_read else "未读（点击该行即标记为已读）"
                item.setToolTip(str(ev.get("raw") or text) + "\n状态：" + state_tip)
                self.log_table.setItem(r, c, item)
            if target_seq is not None and ev.get("seq") == target_seq:
                target_row = r
        if target_row is not None:
            self.log_table.selectRow(target_row)
        else:
            self._selected_log_event = None
            self.log_detail.clear()
        self.log_table.blockSignals(False)
        self.log_table.setUpdatesEnabled(True)
        self._update_log_bug_button()
        self._update_log_action_buttons()
        if target_row is not None:
            self.log_table.scrollToItem(self.log_table.item(target_row, 1))
        elif self.log_follow.isChecked() and self.log_table.rowCount():
            self.log_table.scrollToBottom()

    def _update_log_action_buttons(self):
        if hasattr(self, "log_read_all_btn"):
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
        if item.column() != 0 or not hasattr(self, "log_multi") or not self.log_multi.isChecked():
            return
        ev_item = self.log_table.item(item.row(), 1)
        ev = ev_item.data(Qt.UserRole) if ev_item else None
        if not isinstance(ev, dict) or ev.get("seq") is None:
            return
        if item.checkState() == Qt.Checked:
            self._checked_log_seqs.add(ev.get("seq"))
        else:
            self._checked_log_seqs.discard(ev.get("seq"))
        self._update_log_bug_button()

    def on_log_selected(self):
        rows = self.log_table.selectionModel().selectedRows()
        if not rows:
            self._selected_log_event = None
            self.log_detail.clear()
            self._update_log_bug_button()
            return
        item = self.log_table.item(rows[0].row(), 1)
        ev = item.data(Qt.UserRole) if item else None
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
            self._render_log_table()
            self._update_log_summary()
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
        raw = str(ev.get("raw") or "")
        if raw and raw != str(ev.get("text") or ""):
            lines.append("原始：%s" % raw[:1400])
        self.log_detail.setPlainText("\n".join(lines))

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
        self.statusBar().showMessage("已清除 %d 条已读日志（重启后不再显示）" % len(to_clear))

    def on_copy_log_filtered(self):
        lines = []
        for r in range(self.log_table.rowCount()):
            vals = []
            for c in range(1, self.log_table.columnCount()):
                item = self.log_table.item(r, c)
                vals.append(item.text() if item else "")
            lines.append(" | ".join(vals))
        QApplication.clipboard().setText("\n".join(lines))
        self.statusBar().showMessage("已复制 %d 条筛选结果" % len(lines))

    def on_clear_log_view(self):
        self._log_events.clear()
        self._selected_log_event = None
        self._checked_log_seqs.clear()
        self.log_detail.clear()
        self.log_table.setRowCount(0)
        self._update_log_bug_button()
        self._update_log_action_buttons()
        self.log_summary.setText("视图已清空，等待新日志…")
        self.overview_log.clear()

    def _fill_failures(self, rows: list[dict]):
        self.fail_table.setRowCount(0)
        self._selected_failure = None
        self.use_failure_btn.setEnabled(False)
        for row in rows:
            r = self.fail_table.rowCount()
            self.fail_table.insertRow(r)
            vals = [str(row.get("time") or "")[:19], str(row.get("op") or ""),
                    str(row.get("code") or ""), str(row.get("message") or "")]
            for c, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(Qt.UserRole, row)
                tooltip = text if c == 3 else text
                item.setToolTip(tooltip)
                self.fail_table.setItem(r, c, item)

    def on_failure_selected(self):
        rows = self.fail_table.selectionModel().selectedRows()
        if not rows:
            self._selected_failure = None
            self.use_failure_btn.setEnabled(False)
            return
        item = self.fail_table.item(rows[0].row(), 0)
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
        self.statusBar().showMessage("正在启动桥…")

        def work():
            return backend.start_bridge()

        def done(res):
            code, out = res
            self.statusBar().showMessage("启动桥：%s" % ("成功" if code == 0 else "失败（code %s）" % code))
            if code != 0:
                QMessageBox.warning(self, "启动桥失败", out or "未知错误")
            else:
                self._refresh_soon(900)

        self.run_async(work, done, self._on_action_error)
        if hasattr(self, "start_bridge_btn"):
            self.start_bridge_btn.setEnabled(False)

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
            return backend.sync_skill()

        def done(res):
            code, out = res
            self.statusBar().showMessage("同步技能：%s" % ("完成" if code == 0 else "失败（code %s）" % code))
            dlg = TextDialog(self, "同步技能", out or ("完成" if code == 0 else "失败"))
            dlg.exec()
            self._refresh_soon(300)

        self.run_async(work, done, self._on_action_error)

    def on_copy_mcp(self):
        QApplication.clipboard().setText(backend.mcp_config_text())
        self.statusBar().showMessage("已复制 MCP 配置 JSON 到剪贴板")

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
        for key, lbl in self.env_labels.items():
            val = cfg.get(key, "")
            if key == "port":
                val = str(val) if val else "自动（读 .bridge-port / 47901+）"
            lbl.setText(str(val) if val else "（未配置）")
        skill_ok = bool(cfg.get("skillInstalled"))
        self.skill_pill.setText("已安装" if skill_ok else "未安装")
        self.skill_pill.setStyleSheet(
            "background: %s; color: #0B1220;" % (theme.COLORS["ok"] if skill_ok else theme.COLORS["warn"]))
        self.agent_path_label.setText("技能目录：%s\nMCP 脚本：%s" % (cfg.get("skillDir"), cfg.get("mcpScript")))
        self.mcp_text.setPlainText(backend.mcp_config_text())
        if hasattr(self, "bug_intro_label"):
            self.bug_intro_label.setText(
                "只填标题、现象和邮箱即可发送。收件人：%s" % (cfg.get("bugMailTo") or "—"))
        default_update = (
            "ForgeDock %s（MVP） · SW Forge %s\n"
            "更新源：GitHub Releases · %s\n"
            "状态：点击“检查更新”读取最新 Release；“打开发布页 / 下载”打开仓库 Release 页面。"
            % (backend.LAUNCHER_VERSION, cfg.get("repoVersion") or backend.app_version(), backend.GITHUB_REPO))
        self.update_label.setText(self._update_status_override or default_update)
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
        return server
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
        }
    except Exception as exc:  # noqa: BLE001
        monitor_info = {"error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        tree = skilltree.load_tree_data(
            backend.REPO_ROOT / "contract.json", backend.REPO_ROOT / "package.json")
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
        "logMonitor": monitor_info,
        "skillTree": tree_info,
        "devLocalScan": dev_info,
        "githubAuth": gh_status,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main():
    if "--selftest" in sys.argv:
        raise SystemExit(run_selftest_cli())
    page = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--page" and i + 1 < len(sys.argv):
            mapping = {"overview": 0, "bug": 1, "logs": 2, "tree": 3, "progress": 3,
                       "skilltree": 3, "settings": 4, "dev": 5, "developer": 5}
            page = mapping.get(sys.argv[i + 1].lower(), 0)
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