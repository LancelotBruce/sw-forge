# -*- coding: utf-8 -*-
"""ForgeDock dark theme."""

COLORS = {
    "bg": "#0B1220",
    "panel": "#111B2E",
    "input": "#0D1728",
    "border": "#23324D",
    "text": "#E6EDF7",
    "muted": "#8EA3C2",
    "accent": "#FF7A1A",
    "accent2": "#37D3C0",
    "ok": "#42D392",
    "warn": "#F5C451",
    "err": "#FF5C6C",
    "warnBg": "#2B2414",
    "errBg": "#2A1620",
    "runningBg": "#16243A",
    "purple": "#A78BFA",
}

QSS = """
QMainWindow, QWidget#root { background: #0B1220; }
QDialog { background: #0B1220; }
QWidget { color: #E6EDF7; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 13px; }
QLabel { background: transparent; }
QLabel#brandTitle { font-size: 17px; font-weight: 800; color: #FFFFFF; }
QLabel#brandSub { font-size: 11px; color: #8EA3C2; }
QLabel#pageTitle { font-size: 22px; font-weight: 800; color: #FFFFFF; }
QLabel#pageSub { font-size: 12px; color: #8EA3C2; }
QLabel#sectionTitle { font-size: 14px; font-weight: 700; color: #E6EDF7; }
QLabel#muted { color: #8EA3C2; }
QLabel#mono { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px; color: #B9C8DF; }
QLabel#pill { border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 700; }
QFrame#card { background: #111B2E; border: 1px solid #23324D; border-radius: 12px; }
QFrame#statCard { background: #111B2E; border: 1px solid #23324D; border-radius: 12px; }
QFrame#topbar { background: #0E1729; border-bottom: 1px solid #1D2B45; }
QFrame#topbarSep { background: #23324D; border: none; }
QFrame#hline { background: #23324D; max-height: 1px; border: none; }
QFrame#alertBanner { background: #2A1620; border: 1px solid #6B2B3A; border-radius: 8px; }
QFrame#overviewBar { background: #111B2E; border: 1px solid #23324D; border-radius: 10px; }
QLabel#actionCount {
    background: #16233A; color: #DCE8FA; border: 1px solid #2A3C5A;
    border-radius: 11px; padding: 4px 12px; font-size: 12px; font-weight: 700;
}
QLabel#problemSummary {
    background: #141F32; border: 1px solid #2A3C5A; border-radius: 10px;
    padding: 4px 10px; font-size: 12px;
}

QPushButton {
    background: #1A2942; border: 1px solid #2D4162; border-radius: 8px;
    padding: 8px 14px; color: #E6EDF7; font-weight: 500;
}
QPushButton:hover { background: #223654; border-color: #3E5A82; }
QPushButton:pressed { background: #16233A; }
QPushButton:disabled { color: #657995; background: #121D31; border-color: #1D2C45; }
QPushButton#primary { background: #FF7A1A; border-color: #FF7A1A; color: #0B1220; font-weight: 800; }
QPushButton#primary:hover { background: #FF8E3D; border-color: #FF8E3D; }
QPushButton#primary:pressed { background: #E96A0F; }
QPushButton#primary:disabled { background: #5A412A; border-color: #5A412A; color: #A89580; }
QPushButton#danger { background: #3A1B26; border-color: #6B2B3A; color: #FF8B98; }
QPushButton#danger:hover { background: #4A2231; border-color: #8D394C; }
QPushButton#exitSmall {
    background: #3A1B26; border: 1px solid #6B2B3A; color: #FF8B98;
    border-radius: 7px; padding: 2px 10px; font-size: 12px; font-weight: 600;
}
QPushButton#exitSmall:hover { background: #4A2231; border-color: #8D394C; color: #FFFFFF; }
QPushButton#exitSmall:pressed { background: #2E1620; }
QPushButton#ghost { background: transparent; border: 1px solid #2A3C5A; color: #B9C8DF; }
QPushButton#ghost:hover { background: #16233A; color: #FFFFFF; }
QPushButton#ghostSmall {
    background: transparent; border: 1px solid #2A3C5A; color: #B9C8DF;
    border-radius: 7px; padding: 2px 8px; font-size: 11px; font-weight: 600;
}
QPushButton#ghostSmall:hover { background: #16233A; color: #FFFFFF; }
QPushButton#nav {
    text-align: center; padding: 8px 12px; border: none; background: transparent;
    color: #9FB2D0; border-radius: 8px; font-size: 13px; font-weight: 600;
}
QPushButton#nav:hover { background: #16233A; color: #FFFFFF; }
QPushButton#nav:checked {
    background: #20314C; color: #FFFFFF; border-bottom: 3px solid #FF7A1A;
    padding: 8px 12px 5px 12px;
}

QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background: #0D1728; border: 1px solid #2A3C5A; border-radius: 8px;
    padding: 6px 8px; color: #E6EDF7; selection-background-color: #2D5C8A;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 1px solid #FF7A1A;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #111B2E; border: 1px solid #2A3C5A; selection-background-color: #223654; }
QPlainTextEdit#logView, QPlainTextEdit#consoleOut, QTextEdit#resultView {
    font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px;
}
QListWidget, QTableWidget {
    background: #0D1728; border: 1px solid #23324D; border-radius: 8px;
    alternate-background-color: #111B2E; gridline-color: #1E2C44; outline: none;
}
QListWidget::item { padding: 5px 6px; border-radius: 4px; }
QListWidget#actionList {
    background: #111B2E; border: 1px solid #23324D; border-radius: 12px; padding: 8px;
}
QListWidget#actionList::item { padding: 3px 10px; border-radius: 8px; margin: 0; }
QListWidget#actionList::item:selected { background: #223654; color: #FFFFFF; }
QListWidget#actionList::item:hover { background: #16233A; }
QListWidget::item:hover { background: #16233A; }
QListWidget::item:selected { background: #223654; color: #FFFFFF; }
QTreeWidget {
    background: #0D1728; border: 1px solid #23324D; border-radius: 8px;
    outline: none; padding: 8px 6px;
}
QTreeWidget::item { padding: 6px 4px; border-radius: 4px; }
QTreeWidget::item:hover { background: #16233A; }
QTreeWidget::item:selected { background: #223654; color: #FFFFFF; }
QTabWidget::pane {
    border: 1px solid #23324D; border-radius: 10px; background: #111B2E; top: -1px;
}
QTabBar::tab {
    background: transparent; color: #8EA3C2; padding: 9px 18px;
    border: none; font-weight: 600;
}
QTabBar::tab:hover { color: #FFFFFF; }
QTabBar::tab:selected { color: #FFFFFF; border-bottom: 2px solid #FF7A1A; }
QTableWidget::item { padding: 4px; }
QTableWidget::item:selected { background: #223654; color: #FFFFFF; }
QTableWidget::indicator { width: 15px; height: 15px; border-radius: 4px; border: 1px solid #3A4F73; background: #0D1728; }
QTableWidget::indicator:checked { background: #FF7A1A; border-color: #FF7A1A; }
QHeaderView::section {
    background: #16233A; border: none; border-bottom: 1px solid #23324D;
    padding: 6px; color: #9FB2D0; font-weight: 600;
}
QTableCornerButton::section { background: #16233A; border: none; }
QCheckBox { spacing: 6px; color: #C9D6E8; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #3A4F73; background: #0D1728; }
QCheckBox::indicator:checked { background: #FF7A1A; border-color: #FF7A1A; }
QCheckBox#errorFilterCheck { color: #D7E3F5; font-weight: 600; }
QCheckBox#errorFilterCheck:checked { color: #FFB4BD; font-weight: 800; }
QCheckBox#errorFilterCheck::indicator:checked { background: #FF5C6C; border-color: #FF5C6C; }
QScrollBar:vertical { background: #0D1728; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #2A3C5A; min-height: 28px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #3E5A82; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QScrollBar:horizontal { background: #0D1728; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #2A3C5A; min-width: 28px; border-radius: 5px; }
QStatusBar { background: #0E1729; color: #8EA3C2; border-top: 1px solid #1D2B45; }
QStatusBar::item { border: none; }
QToolTip { background: #16233A; color: #E6EDF7; border: 1px solid #2A3C5A; padding: 4px; }
"""