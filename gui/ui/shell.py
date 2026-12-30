"""主窗口：顶栏 + 主导航 + 页面栈 + 阅览面板 + 状态栏。

信息架构沿用 Web 原型 v2 的「一个工作台 + 功能页 + 常驻面板」，但这一版按用户
口径做了一次**合并与搬家**（见 ``NAV_ITEMS``）：六项 = 五个主项（全目 / 导入 /
AI 问答 / 标注 / 配置）+ 一个**右对齐**的「库信息」。

合并的两对：

* **全目 + 检索** → 一页（子页签）。加圈定的唯一入口在全目页（「圈定所选」），
  而圈定只在检索里生效；分成两页时「圈定了什么」在两页之间看不见。
* **导入 + 作业** → 一页（子页签）。同一条流水线的两端：导入管这趟跑得怎样，
  作业管历史上每一次。

搬家的两项：

* **AI 代检索**从一个子页变成「检索」子页里的一块（``ui/recallpanel.py``），
  因为它与一般检索共用同一套范围与同一个出口；
* **库信息**移到顶栏最右（``NavBar(trailing=…)``）——它是「关于这个库」的说明，
  不是工作流上的一站。

M4-A 立下的「页面之间不互相调用」这条规矩继续成立：占位页的出口一律是信号，
由本窗口落地（``open_export`` / ``apply_ai_query`` / ``goto_mark``）。

「阅览面板」是右侧常驻面板而不是一个页面：它与检索/全目共享同一份
「当前文献 + 当前页」状态，关掉它**不改变浏览栈**——原型里
「收起 ≠ 返回」的语义在这里继续成立。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMainWindow, QPushButton, QSplitter,
    QStackedWidget, QVBoxLayout, QWidget,
)

from .. import paths
from ..core.library import Library
from ..core.session import Session
from . import widgets as W
from .askpage import AskPage
from .catalogpage import CatalogPage
from .configpage import ConfigPage
from .exportdialog import ExportDialog
from .importpage import ImportPage
from .infopage import InfoPage
from .jobspage import JobsPage
from .markpage import MarkPage
from .mergedpage import MergedPage
from .reader import ReaderPanel
from .searchpage import SearchPage
from .workers import make_task, submit

#: 主导航（key 稳定，UI 文案可改）。
#:
#: 「全目」排最左，且**把检索并了进来**——用户口径：「圈定条目和检索直接相关」。
#: 「AI 问答」单独一项（它不依附检索，只要圈定一个范围就能问）；代检索则进了
#: 检索子页。「标注」仍在配置之前：它属于生产流程，配置是末尾的设置区。
NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("catalog", "全目"),
    ("import", "导入"),
    ("ai", "AI 问答"),
    ("mark", "标注"),
    ("config", "配置"),
)

#: 右对齐的那一组（顶栏最右）。仍是同一个 ``QButtonGroup``，
#: 所以「库信息」被选中时主区不会同时亮着一项。
NAV_TRAILING: tuple[tuple[str, str], ...] = (
    ("info", "库信息"),
)

#: 合并页的子页签（key 稳定；**顺序即默认子页**——全目页在最左，所以默认是全目）
MERGED_CATALOG_SUBS: tuple[tuple[str, str], ...] = (
    ("catalog", "全目"),
    ("search", "检索"),
)
MERGED_IMPORT_SUBS: tuple[tuple[str, str], ...] = (
    ("import", "导入"),
    ("jobs", "作业"),
)

#: 已成为**子页**的老 key → ``(顶级 key, 子页 key)``。
#: 程序化跳转（``switch_page("search")`` 这类）仍然按子页名说话，映射只此一处。
SUB_ALIASES: dict[str, tuple[str, str]] = {
    "search": ("catalog", "search"),
    "jobs": ("import", "jobs"),
}


class TopBar(QWidget):
    """顶栏：应用名 + 主导航（含右对齐的「库信息」）+ 库统计 + 库路径。"""

    nav = Signal(str)
    pick_library = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TopBar")
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 8, 14, 0)
        box.setSpacing(4)

        row = QHBoxLayout()
        row.setSpacing(12)
        title = QLabel("水渠")
        title.setObjectName("AppTitle")
        row.addWidget(title)
        self.navbar = W.NavBar(NAV_ITEMS, trailing=NAV_TRAILING)
        self.navbar.setObjectName("MainNav")
        self.navbar.changed.connect(self.nav.emit)
        row.addWidget(self.navbar, 1)
        #: 竖分隔线之后就是「库信息」，统计与「切换库…」摆在它左边：
        #: 那两样是**当前库的状态**，紧挨着库信息这一项读起来才成组。
        self.stats = QLabel("")
        self.stats.setObjectName("TopStats")
        row.addWidget(self.stats)
        self.btn_open = QPushButton("切换库…")
        self.btn_open.setProperty("flat", True)
        self.btn_open.clicked.connect(self.pick_library.emit)
        row.addWidget(self.btn_open)
        box.addLayout(row)

        self.path_label = QLabel("")
        self.path_label.setObjectName("LibPath")
        box.addWidget(self.path_label)
        box.addWidget(W.rule())

    def set_stats(self, text: str) -> None:
        self.stats.setText(text)

    def set_path(self, text: str) -> None:
        self.path_label.setText(text)


class StatusBar(QWidget):
    """状态栏：左侧状态文案，中间「库忙」徽章与检索耗时，右侧就绪信息。

    「检索耗时」常显是 M1 真机风险清单第 ⑤ 条的落地：OCR 吃满 GPU 时检索
    会变慢但**不报错**，所以把毫秒数摆在常驻位置，让「变慢」自己看得见。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusBar")
        self._last_ms: int | None = None
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 4, 14, 4)
        row.setSpacing(10)
        self.message = QLabel("就绪")
        row.addWidget(self.message, 1)
        # 库忙徽章：写操作/导入/备份期间显形（不是装饰——它对应真实的排他状态）
        self.busy = QLabel("")
        self.busy.setProperty("badge", "warn")
        self.busy.setVisible(False)
        row.addWidget(self.busy)
        self.query_ms = QLabel("")
        self.query_ms.setProperty("muted", "true")
        row.addWidget(self.query_ms)
        self.right = QLabel("")
        self.right.setProperty("muted", "true")
        row.addWidget(self.right)

    def say(self, text: str) -> None:
        self.message.setText(text)

    def set_right(self, text: str) -> None:
        self.right.setText(text)

    def set_busy(self, busy: bool, reason: str = "") -> None:
        self.busy.setText(f"库忙：{reason}" if reason else "库忙")
        self.busy.setVisible(busy)

    def set_query_ms(self, ms: int | None) -> None:
        """回显「最近一次检索」的耗时；未知时不写 0（0 ms 是假信息）。"""
        self._last_ms = ms
        self.query_ms.setText(f"检索 {ms} ms" if ms else "")


class MainWindow(QMainWindow):
    """主窗口。"""

    def __init__(self, library: Library, *, remember: bool = True) -> None:
        super().__init__()
        self.setWindowTitle("水渠（Redstart）")
        self.resize(1480, 940)
        self.session = Session(library=library)
        #: 是否把库路径记进 ``~/.shiliao/gui.json``。冒烟的沙箱窗口必须关掉，
        #: 否则「上次用过的库」会被改成临时目录。
        self.remember = remember
        self._busy_sub = None
        #: 当前打开的导出对话框（同一时刻只允许一个；跑着的时候不重复开）
        self._export_dlg: ExportDialog | None = None

        root = QWidget()
        box = QVBoxLayout(root)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        self.top = TopBar()
        self.top.nav.connect(self.switch_page)
        self.top.pick_library.connect(self.pick_library)
        box.addWidget(self.top)

        self.split = QSplitter(Qt.Horizontal)
        self.pages = QStackedWidget()
        # 内层页照旧各自建好：**合并只发生在本层**（``MergedPage`` 是壳，
        # 内层页一行不改），所以既有的接线与冒烟对它们的断言都照旧成立。
        self.page_search = SearchPage(self.session)
        self.page_catalog = CatalogPage(self.session)
        self.page_import = ImportPage(self.session)
        self.page_jobs = JobsPage(self.session)
        self.page_info = InfoPage(self.session)
        self.page_ask = AskPage(self.session)
        self.page_mark = MarkPage(self.session)
        self.page_config = ConfigPage(self.session)
        self.merged_catalog = MergedPage(MERGED_CATALOG_SUBS,
                                         {"catalog": self.page_catalog,
                                          "search": self.page_search})
        self.merged_import = MergedPage(MERGED_IMPORT_SUBS,
                                        {"import": self.page_import,
                                         "jobs": self.page_jobs})
        self._page_index = {"catalog": 0, "import": 1, "ai": 2,
                            "mark": 3, "config": 4, "info": 5}
        for page in (self.merged_catalog, self.merged_import, self.page_ask,
                     self.page_mark, self.page_config, self.page_info):
            self.pages.addWidget(page)
        self.merged_catalog.sub_changed.connect(self._on_catalog_sub)
        self.merged_import.sub_changed.connect(self._on_import_sub)
        self.split.addWidget(self.pages)

        self.reader = ReaderPanel(self.session)
        self.reader.setVisible(False)
        self.split.addWidget(self.reader)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.setSizes([900, 560])
        box.addWidget(self.split, 1)

        self.status = StatusBar()
        box.addWidget(self.status)
        self.setCentralWidget(root)

        # 页面信号
        self.page_search.open_doc.connect(self.open_doc)
        self.page_search.status_message.connect(self.status.say)
        self.page_search.scope_changed.connect(self._on_scope_changed)
        self.page_search.query_timing.connect(self.status.set_query_ms)
        self.page_search.export_requested.connect(self.open_export)
        self.page_catalog.open_doc.connect(self.open_doc)
        self.page_catalog.status_message.connect(self.status.say)
        self.page_catalog.scope_request.connect(self._on_scope_request)
        self.page_import.status_message.connect(self.status.say)
        self.page_import.data_changed.connect(self._on_data_changed)
        self.page_jobs.status_message.connect(self.status.say)
        self.page_jobs.open_doc.connect(self.open_doc)
        self.page_info.status_message.connect(self.status.say)
        self.page_info.data_changed.connect(self._on_data_changed)
        self.page_ask.status_message.connect(self.status.say)
        self.page_ask.open_doc.connect(self.open_doc)
        self.page_ask.apply_query_requested.connect(self.apply_ai_query)
        self.page_ask.scope_request.connect(self.goto_search_scope)
        self.page_ask.goto_config.connect(lambda: self.switch_page("config"))
        # AI 代检索（现嵌在检索页里）沿用检索页**当前生效**的字段条件——
        # 否则「圈定 + 字段条件」与「代检索实际用的范围」会是两回事，
        # 而界面上看不出来。
        self.page_search.recall.status_message.connect(self.status.say)
        self.page_search.recall.apply_query_requested.connect(self.apply_ai_query)
        self.page_search.recall.goto_config.connect(
            lambda: self.switch_page("config"))
        self.page_search.recall.filter_supplier = self.page_search.current_filter
        self.page_mark.status_message.connect(self.status.say)
        self.page_mark.goto_config.connect(lambda: self.switch_page("config"))
        #: 标注的扫描 / LLM 补漏是**跨异步**长任务（开 PDF、打网络）：
        #: 同步 ``guard`` 一返回就放开，等于没锁，所以由主窗口代持闸门。
        self.page_mark.busy_requested.connect(self._on_mark_busy)
        self.page_mark.busy_released.connect(self._on_mark_idle)
        self.page_config.status_message.connect(self.status.say)
        self.reader.status_message.connect(self.status.say)
        self.reader.closed.connect(self.close_reader)
        self.reader.data_changed.connect(self._on_data_changed)
        self.reader.export_requested.connect(self.open_export)
        self.reader.mark_requested.connect(self.goto_mark)

        self._busy_sub = self.session.busy.subscribe(self._on_busy)
        self._load_library(initial=True)

    # ---------- 库 ----------

    def _load_library(self, *, initial: bool = False) -> None:
        lib = self.session.library
        self.top.set_path(f"库：{lib.root}   ·   {lib.db_path.name}")
        if not lib.exists():
            self.status.say(f"库不存在：{lib.db_path}")
            self.status.set_right("请用「切换库…」选择一个含 library.sqlite3 的目录")
            return
        if self.remember:
            paths.remember_library(lib.root)
        self._refresh_stats()
        if not initial:
            self.page_catalog.ensure_loaded(force=True)
            self.page_info.ensure_loaded(force=True)
            self.page_jobs.ensure_loaded(force=True)
            self.page_import.ensure_loaded()
            self.page_search.ensure_loaded()
            # 配置页 / AI 问答页 / 标注页只在切过去时懒加载，但换库必须强制作废 ——
            # 换的正是「哪个 config.toml / 哪个库的向量与圈定 / 哪些 doc_id」这件事。
            self.page_config.rebind(self.session)
            self.page_ask.rebind(self.session)
            self.page_mark.rebind(self.session)
        self.status.say("就绪")

    def _refresh_stats(self) -> None:
        """重取库统计（顶栏 + 状态栏右侧）——写完库要跟着动。"""
        lib = self.session.library
        self.top.set_stats("读取统计…")
        task = make_task(lib.stats)
        self._stats_task = task
        task.signals.done.connect(self._on_stats)
        task.signals.failed.connect(self._on_stats_failed)
        submit(task)

    def _on_busy(self, busy: bool, reason: str) -> None:
        self.status.set_busy(busy, reason)

    def _on_mark_busy(self, reason: str) -> None:
        """标注页的跨异步任务（扫描候选 / LLM 补漏）——由主窗口持锁。

        **必须在主线程**：``busy.enter`` 会同步通知所有订阅者，若在后台线程
        调用，订阅回调就会在工作线程里碰控件（M3 的坑）。
        """
        self.session.busy.enter(reason)

    def _on_mark_idle(self) -> None:
        self.session.busy.leave()

    def _on_data_changed(self, note: str) -> None:
        """库内数据被改过：让缓存失效，正在看的页立刻重载，顶栏统计也跟着刷新。

        只失效缓存、不无条件重载——全目/库信息各有一份内存快照，
        不失效就会一直显示旧元数据（改完看不见效果，比报错更难查）。
        """
        self.page_catalog._loaded = False                    # noqa: SLF001
        self.page_info._loaded = False                       # noqa: SLF001
        # 标注页的两张表是「读一次缓存在内存」的：别处（阅览器回填书签页码、
        # CLI）改了标注，不失效就会一直显示旧的。
        self.page_mark._loaded = False                       # noqa: SLF001
        # 合并之后「当前在哪一页」要连子页一起看：作业成了导入的子页，
        # 只看顶级 key 会把「正在看导入」误当成「正在看作业」而白重载一次。
        here = self.current_page()
        sub = self._current_sub(here)
        if here == "catalog":
            if sub != "search":
                self.page_catalog.ensure_loaded(force=True)
        elif here == "import":
            if sub == "jobs":
                self.page_jobs.ensure_loaded(force=True)
        elif here == "info":
            self.page_info.ensure_loaded(force=True)
        elif here == "mark":
            self.page_mark.ensure_loaded(force=True)
        self._refresh_stats()
        if note:
            self.status.say(note)

    # ---------- 导出（M4-A） ----------

    def open_export(self, scope: object) -> None:
        """打开导出对话框（检索页 / 阅览面板共用这一个入口）。

        **用 ``show()`` 而不是 ``exec()``**：``exec()`` 会开一个**嵌套事件循环**，
        冒烟就没法在对话框开着的时候继续点它的按钮（代码会停在那行不返回）。
        模态由 ``setModal(True)`` 提供——父窗口一样点不动，但调用方立刻返回，
        所以「断言与截图共用同一套场景代码」这条规矩在这里继续成立。

        同一时刻只留一个：已经开着就把它提到前面，免得叠出两个对话框
        各自往同一个目录里写。
        """
        dlg = self._export_dlg
        if dlg is not None and dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            return
        dlg = ExportDialog(self.session, scope, self)          # type: ignore[arg-type]
        dlg.setModal(True)
        dlg.status_message.connect(self.status.say)
        dlg.finished.connect(self._on_export_closed)
        self._export_dlg = dlg
        dlg.show()

    def _on_export_closed(self, _result: int) -> None:
        """关闭后丢引用并销毁。跑着的时候 ``closeEvent`` 会 ``ignore``，
        ``finished`` 也就不会发——所以这里不会打断正在进行的导出。"""
        dlg = self._export_dlg
        self._export_dlg = None
        if dlg is not None:
            dlg.deleteLater()

    def switch_library(self, path: str | Path) -> None:
        """切换库：换 Session → 各页强制重载 → 关掉阅览面板与导出对话框。

        换库等于换 Library、换 BusyGate —— 订阅必须**重挂**，否则新库的
        「库忙」通知没人接（旧 gate 已随旧 Library 废弃）。M3 的导入页与
        库信息页各自持有订阅，所以它们各有自己的 ``rebind_busy()``。
        """
        self.close_reader()
        if self._export_dlg is not None:
            # 导出对话框指着旧库的 export 目录；跑着的时候 close() 会转成
            # 「停止 + 隐藏」（见 ExportDialog.closeEvent），不会把线程跑丢。
            self._export_dlg.close()
            self._export_dlg = None
        from src.db import init_library
        conn, _ran = init_library(path)
        conn.close()
        self.session = Session(library=Library(path))
        for page in (self.page_catalog, self.page_import, self.page_info):
            page.session = self.session
        # 检索页自己持着代检索面板（面板里可能有一份跑了一半的运行状态），
        # 所以它走 rebind 而不是直接换 session。
        self.page_search.rebind(self.session)
        self.page_jobs.rebind(self.session)
        # 标注页持有「当前选中的 doc_id」与两张表的缓存，换库必须整体作废 ——
        # 旧库的 doc_id 在新库里可能是另一本书。
        self.page_mark.rebind(self.session)
        self.reader.session = self.session
        self.reader.rebind_busy()
        self.page_import.rebind_busy()
        self.page_info.rebind_busy()
        self._busy_sub = self.session.busy.subscribe(self._on_busy)
        self.page_search._loaded = False                     # noqa: SLF001
        self.page_search.reset()
        self.page_catalog._loaded = False                    # noqa: SLF001
        self.page_info._loaded = False                       # noqa: SLF001
        self.page_import._loaded = False                     # noqa: SLF001
        self.status.set_query_ms(None)
        self._load_library()

    def pick_library(self) -> None:
        start = str(self.session.library.root)
        chosen = QFileDialog.getExistingDirectory(
            self, "选择资料库目录（含 library.sqlite3）", start)
        if chosen:
            self.switch_library(chosen)

    def _on_stats(self, data: object) -> None:
        s = dict(data or {})                                # type: ignore[arg-type]
        vector = s.get("vector") or {}
        done, vec = vector.get("done_pages"), vector.get("vectorized_pages")
        ratio = f"{vec / done:.1%}" if done and vec is not None else "—"
        self.top.set_stats(
            f"文献 {s.get('documents', '—')} · 页 {s.get('pages', '—')}"
            f" · {s.get('db_size_mb', '—')} MB · 向量 {ratio}")
        self.status.set_right(
            f"嵌入模型 {vector.get('model') or '未嵌入'}"
            f" · 低置信页 {s.get('low_conf_pages', '—')}")

    def _on_stats_failed(self, message: str) -> None:
        self.top.set_stats("统计读取失败")
        self.status.say(f"统计读取失败：{message}")

    # ---------- 页面切换 ----------

    def switch_page(self, key: str, *, sub: str | None = None) -> None:
        """切页。``key`` 可以是顶级项，也可以是**已并入子页的老 key**。

        ``switch_page("search")`` / ``switch_page("jobs")`` 仍然照用（映射只在
        ``SUB_ALIASES`` 一处）——很多调用方（``apply_ai_query`` / ``goto_search_scope``）
        说的是「去检索」，不该逼它们知道检索现在是谁的子页。
        ``sub=`` 可显式指定子页（如「去圈定」必须落在**全目**子页，因为
        「圈定所选」在那儿）。

        **必须同步顶栏高亮**：``NavBar`` 是高亮状态的真源，而程序化跳转不经过
        按钮点击；不补这一句就会出现「页面换了、顶栏还亮着上一项」
        （M4-C 起就存在的老毛病，这一版顺手修掉）。
        """
        top, alias_sub = SUB_ALIASES.get(key, (key, None))
        if top not in self._page_index:
            return
        self.pages.setCurrentIndex(self._page_index[top])
        # 合并页的落点：老 key 的别名（``search`` / ``jobs``）指向具体子页；
        # 顶级 key（``catalog`` / ``import``）回它的**第一个子页**——
        # 点顶栏「全目」就该看到全目表，而不是停在上一回离开时的「检索」上。
        target = sub or alias_sub or self._default_sub(top)
        if target is not None:
            self._show_sub(top, target)
        self._ensure_sub(top, target or self._current_sub(top))
        self.top.navbar.set_current(top, emit=False)

    def current_page(self) -> str:
        """当前**顶级**页的 key（合并页返回壳的 key：``catalog`` / ``import``）。"""
        for key, idx in self._page_index.items():
            if self.pages.currentIndex() == idx:
                return key
        return ""

    def _merged(self, top: str) -> MergedPage | None:
        if top == "catalog":
            return self.merged_catalog
        if top == "import":
            return self.merged_import
        return None

    def _current_sub(self, top: str) -> str:
        merged = self._merged(top)
        return merged.current_sub() if merged is not None else ""

    def _default_sub(self, top: str) -> str | None:
        """合并页的第一个子页；不是合并页则 ``None``。"""
        merged = self._merged(top)
        return merged.sub_keys()[0] if merged is not None else None

    def _show_sub(self, top: str, sub: str) -> None:
        merged = self._merged(top)
        if merged is not None:
            merged.show_sub(sub, emit=False)

    def _on_catalog_sub(self, sub: str) -> None:
        self._ensure_sub("catalog", sub)

    def _on_import_sub(self, sub: str) -> None:
        self._ensure_sub("import", sub)

    def _ensure_sub(self, top: str, sub: str) -> None:
        """懒加载「当前真正看得见的那一页」。合并页里两个子页各有一份缓存。"""
        if top == "catalog":
            if sub == "search":
                self.page_search.ensure_loaded()
            else:
                self.page_catalog.ensure_loaded()
        elif top == "import":
            if sub == "jobs":
                self.page_jobs.ensure_loaded()
            else:
                self.page_import.ensure_loaded()
        elif top == "ai":
            self.page_ask.ensure_loaded()
        elif top == "mark":
            self.page_mark.ensure_loaded()
        elif top == "config":
            self.page_config.ensure_loaded()
        elif top == "info":
            self.page_info.ensure_loaded()

    # ---------- 阅览 ----------

    def open_doc(self, doc_id: int, page_no: object = None) -> None:
        """打开阅览面板。**不改变浏览栈**（关掉它也不等于「返回」）。"""
        first_time = not self.reader.isVisible()
        self.reader.setVisible(True)
        if first_time:
            self.split.setSizes([max(760, self.width() - 620), 600])
        self.reader.open_doc(int(doc_id), int(page_no) if page_no else None)

    def close_reader(self) -> None:
        self.reader.setVisible(False)
        self.status.say("已关闭阅览面板（浏览栈未变）")

    # ---------- 圈定 ----------

    def _on_scope_request(self, ids: list) -> None:
        added = 0
        for doc_id in ids:
            row = self.session.library.doc(int(doc_id))
            title = str(row.get("title") or "") if row else ""
            if self.page_search.add_to_scope(int(doc_id), title):
                added += 1
        if added:
            # 圈定只在「检索」子页里看得见（范围条在那儿），所以顺手切过去：
            # 留在全目子页上，用户点完「圈定所选」会觉得什么都没发生。
            self.switch_page("search")
            self.status.say(f"已圈定 {added} 部：{self.session.scope_label()}")
        else:
            self.status.say("所选文献都已在圈内")

    def _on_scope_changed(self) -> None:
        self.status.say(self.session.scope_label())

    # ---------- AI（M4-C / M4-F） ----------

    def apply_ai_query(self, payload: object) -> None:
        """AI 代检索的出口：把词灌进检索框**并真跑一次**。

        为什么要绕一圈经过本窗口：``SearchPage`` 是唯一拥有「检索」这项能力的
        地方（查询框、模式、圈定、字段条件、结果表、下钻）。代检索面板自己再实现
        一遍检索 = 两套口径，而它们**必须**一样（代检索说命中 2 部，检索页就得
        看到 2 部）。所以这里有且只有一条路：切到检索子页 → 灌词 → 调它的
        ``run_search``。代检索现在虽然就嵌在检索页里，这条规矩照样不走样。
        """
        data = dict(payload or {})                      # type: ignore[arg-type]
        terms = list(data.get("terms") or [])
        if not terms:
            self.status.say("没有可用的检索词")
            return
        self.switch_page("search")
        self.page_search.apply_query(terms, str(data.get("mode") or "or"),
                                     near=data.get("near"))
        self.status.say(f"已把代检索的词灌进检索框：{' '.join(terms)}")

    def goto_search_scope(self) -> None:
        """「去圈定」：切到**全目**子页并说明怎么做（**不替用户圈**）。

        必须落在全目子页而不是检索子页：圈定的唯一入口是那里的「圈定所选」，
        而「切到检索页」在合并之前是对的，合并之后会把人送到一个没有那个按钮
        的地方。
        """
        self.switch_page("catalog", sub="catalog")
        self.status.say(
            "在全目页勾选文献后点「圈定所选」；圈定后回「AI 问答」即可提问")

    # ---------- 标注（M4-D） ----------

    def goto_mark(self, doc_id: int, page_no: int) -> None:
        """阅览器的「标注本页…」出口：切到标注页并带上下文。

        与 ``apply_ai_query`` 同一条规矩 —— **页面之间不互相调用**，
        由 shell 落地：切页 → 让标注页选中该文献与页号。
        """
        self.switch_page("mark")
        self.page_mark.focus_doc(doc_id, page_no)
        self.status.say(f"已切到标注页（#{doc_id} 第 {page_no} 页）")
