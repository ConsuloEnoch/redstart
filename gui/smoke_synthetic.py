"""不依赖个人真库的最小 GUI/业务集成冒烟。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.backup import backup, verify_backup
from src.db import init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine

from .app import create_app
from .core.library import Library
from .ui.shell import MainWindow


def _seed(root: Path) -> None:
    consume = root / "consume"
    (consume / "申報剪報.txt").write_text(
        "民國二十五年上海關鍵報導\f第二頁保路運動", encoding="utf-8")
    (consume / "張瀾文集.txt").write_text(
        "張瀾先生與四川教育", encoding="utf-8")
    ingest(root, MockEngine())


def main(*, shots: bool = False) -> int:
    with tempfile.TemporaryDirectory(prefix="shiliao-gui-smoke-") as td:
        root = Path(td) / "demo"
        conn, ran = init_library(root)
        conn.close()
        assert ran[-1] == 9
        _seed(root)
        lib = Library(root)
        assert lib.exists()
        rows, total = lib.search_grouped("关键")
        assert total == 1 and rows
        assert len(lib.catalog()[0]) == 2
        app = create_app([])
        win = MainWindow(lib, remember=False)
        win.show()
        app.processEvents()
        assert win.page_catalog is not None and win.page_search is not None
        snap = backup(root, note="synthetic GUI smoke")
        assert verify_backup(snap["snapshot"])["valid"]
        if shots:
            out = Path(__file__).resolve().parent / "shots"
            out.mkdir(parents=True, exist_ok=True)
            assert win.grab().save(str(out / "synthetic-main.png"))
        win.close()
        app.processEvents()
        print("synthetic GUI smoke: 8/8 passed")
    return 0

