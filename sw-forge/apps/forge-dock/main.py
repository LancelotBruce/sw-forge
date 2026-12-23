# -*- coding: utf-8 -*-
"""ForgeDock · 锻坞 —— SW Forge 桌面控制台（MVP）。

启动：pythonw.exe main.py
功能：概览状态、桥控制、通用 op 操作台、Bug 上报包、Agent/MCP 接入信息、托盘常驻。
"""
from __future__ import annotations

import json
import os
import sys
import time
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
    QSizePolicy, QButtonGroup,
)
from PySide6.QtCore import QUrl

import backend
import theme

APP_DIR = Path(__file__).resolve().parent
ICON_PATH = APP_DIR / "assets" / "forgedock.ico"
PNG_PATH = APP_DIR / "assets" / "forgedock.png"
PAGE_META = [
    ("概览", "桥、SolidWorks、Agent 与最近状态"),
    ("操作台", "调用任意 op；写操作仍走桥原有守卫"),
    ("Bug 上报", "生成脱敏报告包与 .eml 草稿，由本机邮件客户端发送"),
    ("设置与关于", "环境路径、Agent 接入与版本信息"),
]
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


class ForgeDockWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ForgeDock · 锻坞")
        if ICON_PATH.is_file():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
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
        self._update_status_override = ""
        self._latest_release_url = backend.RELEASES_URL
        self._build_ui()
        self._build_tray()
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.refresh_all)
        self._timer.start()
        self._refresh_settings_view(self._settings_cache)
        self._load_ops_list()
        self.refresh_bug_history()
        QTimer.singleShot(120, self.refresh_all)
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
        self.refresh_btn = _button("刷新状态", ghost=True, tip="重新读取桥、SolidWorks、日志与 Bug 报告")
        self.refresh_btn.clicked.connect(self.refresh_all)
        header.addWidget(self.refresh_btn)
        rv.addLayout(header)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_overview_page())
        self.stack.addWidget(self._build_console_page())
        self.stack.addWidget(self._build_bug_page())
        self.stack.addWidget(self._build_settings_page())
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
        s = QLabel("锻坞 · SW Forge 控制台")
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

        actions = QFrame()
        actions.setObjectName("card")
        av = QVBoxLayout(actions)
        av.setContentsMargins(16, 12, 16, 14)
        av.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(_section_title("快捷操作"))
        head.addStretch(1)
        head.addWidget(_muted("全部通过本地桥执行，不直接操作 SolidWorks COM"))
        av.addLayout(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        start_btn = _button("启动桥", tip="调用 tools/sw-forge-bridge/sw.ps1 -Up")
        start_btn.clicked.connect(self.on_start_bridge)
        self.start_bridge_btn = start_btn
        reload_btn = _button("重载桥")
        reload_btn.clicked.connect(self.on_reload_bridge)
        selftest_btn = _button("自检 selftest")
        selftest_btn.clicked.connect(lambda: self.run_quick_op("selftest", {}))
        health_btn = _button("健康检查 health_check")
        health_btn.clicked.connect(lambda: self.run_quick_op("health_check", {}))
        recover_btn = _button("恢复 dry-run")
        recover_btn.clicked.connect(lambda: self.run_quick_op("recover", {"dry_run": True}))
        sw_btn = _button("启动 SolidWorks")
        sw_btn.clicked.connect(self.on_open_sw)
        skill_btn = _button("同步技能")
        skill_btn.clicked.connect(self.on_sync_skill)
        bug_btn = _button("生成 Bug 报告", primary=True)
        bug_btn.clicked.connect(lambda: self.switch_page(2))
        copy_mcp_btn = _button("复制 MCP 配置", ghost=True)
        copy_mcp_btn.clicked.connect(self.on_copy_mcp)
        open_work_btn = _button("打开工作目录", ghost=True)
        open_work_btn.clicked.connect(lambda: self._open_path(self._settings_cache.get("work", "")))
        open_cfg_btn = _button("打开配置目录", ghost=True)
        open_cfg_btn.clicked.connect(lambda: self._open_path(str(Path(self._settings_cache.get("configPath", "")).parent)))
        refresh_btn = _button("刷新状态", ghost=True)
        refresh_btn.clicked.connect(self.refresh_all)
        buttons = [
            start_btn, reload_btn, selftest_btn, health_btn,
            recover_btn, sw_btn, skill_btn, bug_btn,
            copy_mcp_btn, open_work_btn, open_cfg_btn, refresh_btn,
        ]
        for i, btn in enumerate(buttons):
            grid.addWidget(btn, i // 4, i % 4)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        av.addLayout(grid)
        layout.addWidget(actions)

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
        lh.addWidget(_section_title("桥日志尾部"))
        lh.addStretch(1)
        lv.addLayout(lh)
        self.overview_log = QPlainTextEdit()
        self.overview_log.setObjectName("logView")
        self.overview_log.setReadOnly(True)
        self.overview_log.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.overview_log.setMaximumBlockCount(400)
        self.overview_log.setMinimumHeight(220)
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
        left_scroll.setFixedWidth(450)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        form_card = QFrame()
        form_card.setObjectName("card")
        fv = QVBoxLayout(form_card)
        fv.setContentsMargins(16, 14, 16, 14)
        fv.setSpacing(10)
        fv.addWidget(_section_title("生成 Bug 报告"))
        fv.addWidget(_muted("会收集环境、桥 health、最近失败 op 与脱敏日志；收件人固定，生成 .eml 草稿后由邮件客户端发送。"))
        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bug_title = QLineEdit()
        self.bug_title.setPlaceholderText("问题标题")
        form.addRow("标题", self.bug_title)
        self.bug_desc = QTextEdit()
        self.bug_desc.setPlaceholderText("现象描述…")
        self.bug_desc.setFixedHeight(66)
        form.addRow("现象", self.bug_desc)
        self.bug_severity = QComboBox()
        self.bug_severity.addItems(["normal", "low", "high", "critical"])
        form.addRow("严重级别", self.bug_severity)
        self.bug_op = QLineEdit()
        self.bug_op.setPlaceholderText("如 feat_edit")
        form.addRow("组件 / op", self.bug_op)
        self.bug_code = QLineEdit()
        self.bug_code.setPlaceholderText("如 EDIT_NOT_SUPPORTED")
        form.addRow("错误码", self.bug_code)
        self.bug_msg = QLineEdit()
        self.bug_msg.setPlaceholderText("错误信息")
        form.addRow("错误信息", self.bug_msg)
        self.bug_steps = QPlainTextEdit()
        self.bug_steps.setPlaceholderText("每行一步…")
        self.bug_steps.setFixedHeight(70)
        form.addRow("复现步骤", self.bug_steps)
        self.bug_expected = QLineEdit()
        form.addRow("预期结果", self.bug_expected)
        self.bug_actual = QLineEdit()
        form.addRow("实际结果", self.bug_actual)
        self.bug_email = QLineEdit()
        self.bug_email.setPlaceholderText("可选；不填则正文留填写位")
        form.addRow("反馈人邮箱", self.bug_email)
        fv.addLayout(form)
        opts = QHBoxLayout()
        self.bug_include_logs = QCheckBox("包含脱敏日志")
        self.bug_include_logs.setChecked(True)
        opts.addWidget(self.bug_include_logs)
        opts.addWidget(QLabel("行数"))
        self.bug_log_lines = QSpinBox()
        self.bug_log_lines.setRange(0, 500)
        self.bug_log_lines.setValue(80)
        opts.addWidget(self.bug_log_lines)
        self.bug_include_health = QCheckBox("探测桥 health")
        self.bug_include_health.setChecked(True)
        opts.addWidget(self.bug_include_health)
        opts.addStretch(1)
        fv.addLayout(opts)
        self.bug_submit_btn = _button("生成报告并查看", primary=True)
        self.bug_submit_btn.clicked.connect(self.on_generate_bug)
        fv.addWidget(self.bug_submit_btn)
        left_scroll.setWidget(form_card)
        layout.addWidget(left_scroll)

        right = QVBoxLayout()
        right.setSpacing(12)
        result_card = QFrame()
        result_card.setObjectName("card")
        rv = QVBoxLayout(result_card)
        rv.setContentsMargins(16, 12, 16, 12)
        rv.setSpacing(8)
        rh = QHBoxLayout()
        rh.addWidget(_section_title("最新生成结果"))
        rh.addStretch(1)
        rv.addLayout(rh)
        self.bug_result = QPlainTextEdit()
        self.bug_result.setObjectName("logView")
        self.bug_result.setReadOnly(True)
        self.bug_result.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.bug_result.setMinimumHeight(160)
        self.bug_result.setPlaceholderText("还没有生成报告。填好左侧表单后点“生成报告并查看”。")
        rv.addWidget(self.bug_result)
        rb = QHBoxLayout()
        self.bug_open_eml_btn = _button("打开 .eml", primary=True)
        self.bug_open_eml_btn.clicked.connect(lambda: self.open_bug_file("eml"))
        self.bug_open_dir_btn = _button("打开报告目录")
        self.bug_open_dir_btn.clicked.connect(lambda: self.open_bug_file("dir"))
        self.bug_copy_btn = _button("复制摘要", ghost=True)
        self.bug_copy_btn.clicked.connect(self.copy_bug_summary)
        rb.addWidget(self.bug_open_eml_btn)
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
        self.bug_history.itemDoubleClicked.connect(lambda *_: self.open_bug_file("eml"))
        hv.addWidget(self.bug_history, 1)
        hb = QHBoxLayout()
        self.hist_open_eml_btn = _button("打开选中 .eml")
        self.hist_open_eml_btn.clicked.connect(lambda: self.open_bug_file("eml", selected=True))
        self.hist_open_dir_btn = _button("打开选中目录", ghost=True)
        self.hist_open_dir_btn.clicked.connect(lambda: self.open_bug_file("dir", selected=True))
        hb.addWidget(self.hist_open_eml_btn)
        hb.addWidget(self.hist_open_dir_btn)
        hb.addStretch(1)
        hv.addLayout(hb)
        right.addWidget(hist_card, 1)
        layout.addLayout(right, 1)
        return page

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
            ("logs", "日志目录"), ("bugs", "Bug 报告目录"),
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
        stop_btn = _button("停止桥", danger=True)
        stop_btn.clicked.connect(self.on_stop_bridge)
        erow.addWidget(stop_btn)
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
            "ForgeDock（锻坞）· SW Forge 桌面控制坞 MVP。关闭窗口会收起到系统托盘，"
            "右键托盘图标可重新显示或退出。所有写操作仍由桥守卫，控制台不绕过权限与文档闸门。"))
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

    def _build_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            return
        self.tray = QSystemTrayIcon(QIcon(str(ICON_PATH)) if ICON_PATH.is_file() else QIcon(), self)
        self.tray.setToolTip("ForgeDock · 锻坞")
        menu = QMenu()
        show_action = QAction("显示 ForgeDock", self)
        show_action.triggered.connect(self.show_from_tray)
        reload_action = QAction("重载桥", self)
        reload_action.triggered.connect(self.on_reload_bridge)
        bug_action = QAction("生成 Bug 报告", self)
        bug_action.triggered.connect(self.show_bug_from_tray)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(show_action)
        menu.addAction(reload_action)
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
        if not 0 <= index < len(PAGE_META):
            return
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        self.page_title.setText(PAGE_META[index][0])
        self.page_sub.setText(PAGE_META[index][1])
        if index == 2:
            self.refresh_bug_history()
        elif index == 3:
            self._refresh_settings_view(backend.settings())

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
        logs = client.log_text(60) if health else "（桥未运行）"
        return {
            "health": health,
            "port": client.port,
            "sw": backend.solidworks_running(),
            "bugs": backend.list_bugs(),
            "fails": backend.recent_failures(12),
            "logs": logs,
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
            self.start_bridge_btn.setEnabled(False)
        else:
            self.client.port = None
            self.card_bridge.set_state("离线", "未检测到本地桥，可点“启动桥”拉起", "err")
            self.side_dot.setStyleSheet("color: %s; font-size: 11px;" % theme.COLORS["err"])
            self.side_bridge.setText("桥：离线")
            self.start_bridge_btn.setEnabled(True)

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
        logs = state.get("logs") or ""
        if logs and logs != self.overview_log.toPlainText():
            self.overview_log.setPlainText(logs)
            self.overview_log.verticalScrollBar().setValue(self.overview_log.verticalScrollBar().maximum())
        self._refresh_settings_view(cfg)
        self.poll_label.setText("最近刷新 " + time.strftime("%H:%M:%S"))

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
        self.switch_page(2)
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
    def on_generate_bug(self):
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
        self.bug_submit_btn.setEnabled(False)
        self.bug_submit_btn.setText("正在生成…")
        self.statusBar().showMessage("正在生成 Bug 报告…")

        def done(data):
            self.bug_submit_btn.setEnabled(True)
            self.bug_submit_btn.setText("生成报告并查看")
            self._last_bug_info = data or {}
            mail = data.get("mail") or {}
            files = data.get("files") or {}
            lines = [
                "Bug ID：%s" % data.get("bugId", "?"),
                "标题：%s" % title,
                "目录：%s" % data.get("dir", "?"),
                "收件人（固定）：%s" % mail.get("to", "?"),
                "主题：%s" % mail.get("subject", "?"),
                "附件：%s" % ("bundle.zip 已内嵌（%s B）" % mail.get("attachmentBytes")
                             if mail.get("attachmentIncluded") else "未内嵌，请手动附上 bundle.zip"),
                "反馈人邮箱：%s" % (mail.get("reporterEmail") or "未填（正文留填写位）"),
                "EML：%s" % (data.get("emlPath") or files.get("eml") or "?"),
                "",
                "说明：%s" % data.get("message", ""),
            ]
            self.bug_result.setPlainText("\n".join(lines))
            self.statusBar().showMessage("已生成 Bug 报告：%s" % data.get("bugId", "?"))
            self.refresh_bug_history()

        def failed(msg):
            self.bug_submit_btn.setEnabled(True)
            self.bug_submit_btn.setText("生成报告并查看")
            self.statusBar().showMessage("生成 Bug 报告失败：%s" % msg[:160])
            QMessageBox.warning(self, "生成 Bug 报告失败", msg)

        self.run_async(lambda: backend.generate_bug_report(payload), done, failed)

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
        default_update = (
            "ForgeDock %s（MVP） · SW Forge %s\n"
            "更新源：GitHub Releases · %s\n"
            "状态：点击“检查更新”读取最新 Release；“打开发布页 / 下载”打开仓库 Release 页面。"
            % (backend.LAUNCHER_VERSION, cfg.get("repoVersion") or backend.app_version(), backend.GITHUB_REPO))
        self.update_label.setText(self._update_status_override or default_update)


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
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main():
    if "--selftest" in sys.argv:
        raise SystemExit(run_selftest_cli())
    page = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--page" and i + 1 < len(sys.argv):
            mapping = {"overview": 0, "console": 1, "bug": 2, "settings": 3}
            page = mapping.get(sys.argv[i + 1].lower(), 0)
    app = QApplication(sys.argv)
    app.setApplicationName("ForgeDock")
    app.setOrganizationName("SW Forge")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    app.setStyleSheet(theme.QSS)
    icon_path = ICON_PATH if ICON_PATH.is_file() else PNG_PATH
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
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