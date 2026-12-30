"""应用装配与入口：QApplication + 主题 + 字体 + 主窗口。"""
from __future__ import annotations

import argparse
import os
import sys

from PySide6.QtWidgets import QApplication

from .workbench import theme
from .ui import fonts as fontmod
from .workbench.window import MainWindow
from .workbench.state import Preferences

APP_NAME = "水渠（Redstart）"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gui", description=f"{APP_NAME} GUI 阶段 1 合成交互样机（不读写实际资料库）")
    ap.add_argument("--library", help="保留兼容参数；阶段 1 样机不会打开或迁移该库")
    ap.add_argument("--offscreen", action="store_true",
                    help="强制离屏渲染（自动截图与冒烟用，等同设置 QT_QPA_PLATFORM=offscreen）")
    return ap


def create_app(argv: list[str] | None = None) -> QApplication:
    """建 QApplication（已装主题与字体）。已存在则复用（冒烟会先建）。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv or sys.argv[:1]))
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("shiliao-kb")
    if not app.property("shiliaoFontsLoaded"):
        fontmod.load_system_fonts()
        app.setProperty("shiliaoFontsLoaded", True)
    app.setStyleSheet(theme.qss())
    return app


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    if args.offscreen:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = create_app(argv)
    from src.runtime_paths import runtime_dir
    window = MainWindow(preferences=Preferences(runtime_dir() / "gui-workbench.json"))
    if args.library:
        window.statusBar().showMessage("收到库参数；阶段 1 合成样机不会打开、迁移或写入实际资料库。")
    window.show()
    return app.exec()


if __name__ == "__main__":                                  # pragma: no cover
    raise SystemExit(main())
