"""阶段 1 合成原生控件离屏冒烟/截图；不打开真实库或保存用户偏好。

python -m gui.smoke_workbench --matrix
缩放由 Qt 离屏进程环境模拟，不改变 Windows 系统设置。
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def case(width: int, height: int, scale: float, output: Path) -> dict:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_SCALE_FACTOR"] = str(scale)
    from PySide6.QtCore import QPoint, QRect
    from gui.app import create_app
    from gui.workbench.window import MainWindow
    from gui.workbench.state import Preferences, Query, Condition, ReaderMode
    app = create_app([]); win = MainWindow(preferences=Preferences())
    logical = (round(width/scale), round(height/scale)); win.resize(*logical); win.show(); app.processEvents()
    assert (win.width(), win.height()) == logical, ("window expanded beyond target", logical, win.size())
    output.mkdir(parents=True, exist_ok=True); prefix = f"{width}x{height}-{round(scale*100)}"
    shots = []; checks = 0

    def check_toolbar():
        nonlocal checks
        widgets = [win.keyword, win.mode, win.search_button, win.advanced_button, win.columns_button, win.preview_button]
        rects = []
        for widget in widgets:
            rect = QRect(widget.mapTo(win.catalog_content, QPoint(0, 0)), widget.size())
            assert win.catalog_content.rect().contains(rect), ("toolbar clipped in content", widget, rect)
            rects.append(rect)
        for i, rect in enumerate(rects):
            for other in rects[i+1:]: assert not rect.intersects(other), ("toolbar overlap", rect, other)
        checks += 1

    def shot(name):
        app.processEvents(); check_toolbar()
        assert (win.width(), win.height()) == logical, ("state expanded window", name, win.size(), logical)
        target = output/(prefix+"-"+name+".png"); assert win.grab().save(str(target)); shots.append(target.name)

    assert win.preview_reader.isHidden(); checks += 1; shot("closed")
    win.session.select_page(True); win.model.refresh_checks(); win.go_page(1)
    assert len(win.session.checked_ids) == 50; win.sort_column(6)
    assert len(win.session.checked_ids) == 50; checks += 2
    win.execute_query(Query(keyword="铁路", conditions=(Condition("title", "contains", "铁路"),)))
    assert not win.session.checked_ids; win.toggle_advanced()
    win.advanced.rows[0][3].setText("未应用条件")
    before = [d.id for d in win.session.results]; win.toggle_advanced()
    assert before == [d.id for d in win.session.results]; win.toggle_advanced(); checks += 2
    win.sync_draft(); win.session.toggle(win.model.rows[0].id, True); win.session.toggle(win.model.rows[2].id, True)
    win.model.refresh_checks(); win.table.setCurrentIndex(win.model.index(1, 1)); win.toggle_preview()
    win.preview_reader.page_spin.setValue(7); app.processEvents()
    win.catalog_scroll.verticalScrollBar().setValue(win.catalog_scroll.verticalScrollBar().maximum())
    app.processEvents()
    assert win.preview_reader.height() >= 320
    for reader_control in (win.preview_reader.title, win.preview_reader.mode, win.preview_reader.page_spin, win.preview_reader.ocr):
        rect = QRect(reader_control.mapTo(win.preview_reader, QPoint(0, 0)), reader_control.size())
        assert win.preview_reader.rect().contains(rect), ("reader control clipped", rect, win.preview_reader.rect())
    checks += 1
    checked = set(win.session.checked_ids); query = win.session.applied; reader_id = win.session.reader_id
    shot("preview")
    win.expand_current(); assert win.session.reader_mode == ReaderMode.EXPANDED; shot("expanded")
    win.return_reader(); app.processEvents()
    assert win.session.reader_page == 7 and win.session.reader_id == reader_id
    assert win.session.checked_ids == checked and win.session.applied == query; checks += 2
    win.close_preview(); win.table.setCurrentIndex(win.model.index(0, 1)); app.processEvents()
    assert win.preview_reader.isHidden() and win.session.reader_page == 7; checks += 1
    win.scope_selected(); scope = win.session.scope_ids
    win.session.toggle(win.model.rows[0].id, True); assert win.session.scope_ids == scope; checks += 1
    heavy = [name for name in sys.modules if name == "paddle" or name.startswith(("paddle.", "fastembed", "onnxruntime", "src.ocr"))]
    assert not heavy, heavy; checks += 1
    win.close(); app.processEvents()
    result = {"physical_target": [width, height], "qt_scale": scale, "logical_client": list(logical),
              "checks_passed": checks, "screenshots": shots, "real_library_access": False,
              "native_model_modules": heavy, "limitation": "Qt 离屏缩放，不是 Windows 桌面 DPI 人工验收"}
    (output/(prefix+".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--width", type=int, default=1366); parser.add_argument("--height", type=int, default=768)
    parser.add_argument("--scale", type=float, default=1)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent/"shots"/"stage-1")
    args = parser.parse_args(argv)
    if args.matrix:
        results = []
        for width, height in [(1366, 768), (1920, 1080)]:
            for scale in (1, 1.25, 1.5):
                subprocess.run([sys.executable, "-X", "utf8", "-m", "gui.smoke_workbench", "--width", str(width), "--height", str(height),
                                "--scale", str(scale), "--output", str(args.output)], check=True)
                results.append(json.loads((args.output/f"{width}x{height}-{round(scale*100)}.json").read_text(encoding="utf-8")))
        (args.output/"matrix.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"workbench matrix: {len(results)}/6 cases; {sum(r['checks_passed'] for r in results)} checks; 18 screenshots")
    else:
        result = case(args.width, args.height, args.scale, args.output)
        print(f"workbench: {args.width}x{args.height} {args.scale*100:g}% · {result['checks_passed']} checks passed")
    return 0


if __name__ == "__main__": raise SystemExit(main())
