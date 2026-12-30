"""阶段 0 蓝灰视觉基线；只影响新版工作台，不删除旧主题。"""


def qss() -> str:
    return '''
    QWidget { font-family: "Noto Sans SC", "Microsoft YaHei"; font-size:14px; color:#1F2937; }
    QMainWindow, QWidget#root { background:#F5F7FA; }
    QWidget#sidebar { background:#EEF2F6; border-right:1px solid #E2E8F0; }
    QLabel[role="title"] { font-size:22px; font-weight:500; }
    QLabel[role="muted"] { color:#64748B; }
    QLabel[role="banner"] { background:#EFF6FF; color:#1D4ED8; padding:8px; border-radius:4px; }
    QLabel[role="error"] { color:#B91C1C; }
    QPushButton, QToolButton { background:#FFFFFF; border:1px solid #CBD5E1; border-radius:4px; padding:6px 10px; }
    QPushButton:hover, QToolButton:hover { background:#EFF6FF; }
    QPushButton:focus, QToolButton:focus { border:2px solid #2563EB; }
    QPushButton[role="primary"] { background:#2563EB; color:#FFFFFF; border-color:#2563EB; }
    QPushButton[role="preview"] { color:#1D4ED8; background:#EFF6FF; border:2px solid #2563EB; font-weight:500; }
    QPushButton[role="danger"] { color:#B91C1C; }
    QPushButton[role="nav"] { background:transparent; border:0; text-align:left; padding:10px 12px; }
    QPushButton[role="nav"]:checked { color:#1D4ED8; background:#DBEAFE; }
    QPushButton:disabled, QToolButton:disabled { color:#64748B; background:#F1F5F9; }
    QLineEdit, QComboBox, QSpinBox { background:#FFFFFF; border:1px solid #CBD5E1; border-radius:4px; padding:5px; }
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color:#2563EB; }
    QFrame[role="panel"] { background:#FFFFFF; border:1px solid #E2E8F0; border-radius:5px; }
    QFrame#batch { background:#DBEAFE; border:0; border-radius:4px; }
    QTableView { background:#FFFFFF; alternate-background-color:#F8FAFC; border:1px solid #E2E8F0;
                 selection-background-color:#DBEAFE; selection-color:#1F2937; gridline-color:#E2E8F0; }
    QHeaderView::section { background:#EEF2F6; color:#475569; padding:8px; border:0; border-bottom:1px solid #E2E8F0; }
    QTextBrowser { background:#FFFFFF; border:1px solid #E2E8F0; padding:10px; }
    QSplitter::handle { background:#E2E8F0; width:6px; }
    QScrollArea { border:0; background:transparent; }
    QTabWidget::pane { border:1px solid #E2E8F0; background:#FFFFFF; }
    QTabBar::tab { padding:9px 14px; background:#F5F7FA; color:#64748B; }
    QTabBar::tab:selected { background:#FFFFFF; color:#1D4ED8; }
    QMenu { background:#FFFFFF; border:1px solid #CBD5E1; padding:4px; }
    QMenu::item { padding:6px 12px; }
    QMenu::item:selected { background:#DBEAFE; }
    QStatusBar { background:#F5F7FA; color:#64748B; }
    '''
