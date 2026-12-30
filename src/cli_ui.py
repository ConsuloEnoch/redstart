"""CLI 渲染层：rich 表格 / 高亮 / 进度条。

- 核心模块（ingest/search/...）保持无 UI；本层只做呈现。
- SK_PLAIN=1 环境变量强制纯文本输出（pytest / 无 tty / 脚本管道场景），
  避免 rich 在非 tty 下与 tty 输出格式不一致导致的脆弱断言。
- 进度 ETA 采用最近 20 页滑动窗口均值：OCR 单页耗时方差大（纯文字页 vs
  密集表格 vs 低质量扫描），全量线性外推会剧烈跳动；窗口未满 20 页时只显示
  已耗时不算 ETA。
"""
from __future__ import annotations

import os
import shutil
import sys
import time
import unicodedata
from collections import deque

PLAIN_ENV = "SK_PLAIN"


def plain_mode() -> bool:
    return os.environ.get(PLAIN_ENV, "").strip() not in ("", "0", "false", "False")


def disp_width(s: str) -> int:
    """字符串在终端的显示宽度：CJK/全角字符占 2 列。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "FW" else 1 for ch in s)


def trunc_disp(s: str, max_width: int) -> str:
    """按显示宽度截断（而非字符数），超宽时以 … 结尾。

    防进度条刷屏的关键：\r 原地刷新与 rich 单行重绘都要求整行
    不超过终端列宽——一旦换行，每次刷新都会"叠"出新行，
    表现为进度条重复打印（Z-Library 长标题可超过 120 列）。
    """
    if disp_width(s) <= max_width:
        return s
    out: list[str] = []
    w = 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in "FW" else 1
        if w + cw > max_width - 1:  # 留 1 列给省略号
            break
        out.append(ch)
        w += cw
    return "".join(out) + "…"


def _fmt_dur(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


class IngestProgress:
    """ingest / reocr 的双行进度渲染。

    事件接口（核心模块通过回调触发，不感知渲染细节）：
    - start(total_units)          开始
    - unit(idx, title)            进入第 idx 个 unit（1-based）
    - doc_pages(title, total)     当前史料共 total 页待处理
    - page_done()                 一页完成（内部计时算滑动窗口 ETA）
    - note(msg)                   零散提示（文件存储/跳过等）
    - close(final)                结束
    """

    WINDOW = 20  # ETA 滑动窗口页数；未满时只显示已耗时

    def __init__(self, engine_name: str = "", *, plain: bool | None = None):
        self.engine_name = engine_name
        self.plain = plain_mode() if plain is None else plain
        self._t0 = time.time()
        self._last_page_t = time.time()
        self._window: deque[float] = deque(maxlen=self.WINDOW)
        self._pages_total = 0
        self._pages_done = 0
        self._global_total: int | None = None
        self._global_done = 0
        self._units_total = 0
        self._units_done = 0
        self._doc_title = ""
        self._progress = None
        self._task_units = None
        self._task_pages = None
        self._line_active = False

    # ---- 事件 ----

    def start(self, total_units: int, total_pages: int | None = None) -> None:
        """total_pages: 全局页预估总量（含库内待续传页）；进度条主条按它推进。"""
        self._units_total = total_units
        self._global_total = total_pages
        self._endline()  # 预检阶段的单行状态就此收尾
        if self.plain or not sys.stdout.isatty():
            self._print(f"[{self.engine_name}] 开始：{total_units} 个单元"
                        + (f"，约 {total_pages} 页待处理" if total_pages else ""))
            return
        from rich.progress import BarColumn, Progress, TextColumn

        self._progress = Progress(
            TextColumn("[bold]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            TextColumn("{task.fields[info]}"),
            transient=False,
        )
        self._progress.start()
        # 主条：全局页进度（与实际情况一致）；副条：单元进度
        self._task_pages = self._progress.add_task(
            "页面", total=total_pages or 1, info="")
        self._task_units = self._progress.add_task(
            "单元", total=total_units or 1, info="")

    def unit(self, idx: int, title: str) -> None:
        self._units_done = idx
        if self._progress is None:
            self._endline()  # 结束上一条单行状态，单元边界换行
            self._print(f"({idx}/{self._units_total}) {title}")
        else:
            self._progress.update(self._task_units, completed=idx,
                                  info=trunc_disp(title, 26))

    def doc_pages(self, title: str, total: int) -> None:
        self._doc_title = title
        self._pages_total = total
        self._pages_done = 0
        self._last_page_t = time.time()
        if self._progress is not None:
            self._progress.update(self._task_pages,
                                  info=f"{trunc_disp(title, 24)} {self._eta_info()}")

    def page_done(self) -> None:
        now = time.time()
        self._window.append(now - self._last_page_t)
        self._last_page_t = now
        self._pages_done += 1
        self._global_done += 1
        info = self._eta_info()
        if self._progress is None:
            glob = (f" | 全局 {self._global_done}/{self._global_total}"
                    if self._global_total else "")
            msg = (f"    {self._doc_title}: {self._pages_done}/{self._pages_total} 页"
                   f" {info}{glob}")
            if sys.stdout.isatty():
                self._line(msg)          # 原地刷新，不刷屏
            elif self._pages_done % 50 == 0 or self._pages_done >= self._pages_total:
                self._print(msg)        # 非 tty（重定向）：稀疏打印
        else:
            short = trunc_disp(self._doc_title, 24)
            if self._global_total is None:
                # 总量未知（reocr）：动态推进，显示页数而非百分比
                self._progress.update(self._task_pages, total=self._global_done,
                                      completed=self._global_done,
                                      info=f"{short} {info}")
            else:
                self._progress.update(self._task_pages, completed=self._global_done,
                                      info=f"{short} {info}")

    def close(self, final: str = "") -> None:
        elapsed = _fmt_dur(time.time() - self._t0)
        if self._progress is not None:
            self._progress.stop()
            self._progress = None
        self._endline()
        if final:
            self._print(final)
        self._print(f"耗时 {elapsed}")

    # ---- 内部 ----

    def _eta_info(self) -> str:
        elapsed = time.time() - self._t0
        remain = ((self._global_total - self._global_done)
                  if self._global_total is not None
                  else (self._pages_total - self._pages_done))
        if remain <= 0:
            return "完成"
        parts = [f"已耗时 {_fmt_dur(elapsed)}"]
        if len(self._window) >= self.WINDOW and self._window:
            avg = sum(self._window) / len(self._window)
            parts.append(f"ETA {_fmt_dur(remain * avg)}")
        return " ".join(parts)

    def _print(self, msg: str) -> None:
        print(msg, flush=True)

    # ---- 单行原地刷新（纯文本模式防刷屏：一个 \r 行承载所有中间状态） ----

    def _line(self, msg: str) -> None:
        """tty 下用 \r 原地刷新同一行；非 tty（重定向）完全静默。

        整行按显示宽度截到终端列宽内（超宽会换行 → 每次刷新叠新行，
        即"进度条重复打印"的根因），并用空格抹掉上一次的行尾残留。
        """
        if sys.stdout.isatty():
            cols = shutil.get_terminal_size().columns
            usable = max(20, cols - 1)
            text = trunc_disp(msg, usable)
            pad = max(0, usable - disp_width(text))
            sys.stdout.write("\r" + text + " " * pad)
            sys.stdout.flush()
            self._line_active = True

    def _endline(self) -> None:
        if self._line_active:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self._line_active = False

    def note(self, msg: str) -> None:
        if self._progress is None:
            self._line(msg)  # 纯文本：原地刷新，不再逐条打新行


# ---------- 检索结果渲染 ----------

def _is_plain() -> bool:
    return plain_mode() or not sys.stdout.isatty()


def _query_terms(query: str) -> list[str]:
    from .search_expression import expression_terms
    return expression_terms(query)


def _find_ranges(text: str, terms: list[str]) -> list[tuple[int, int]]:
    """在归一化文本上定位词区间（OpenCC 逐字映射，偏移与原文一致）。"""
    from .textnorm import find_ranges
    merged = []
    for start, end in sorted(find_ranges(text, terms, ignore_ascii_case=True)):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _mark_plain(text: str, query: str) -> str:
    """纯文本模式的全文标亮：按归一化偏移在原文上逐词包【】（不截断）。"""
    terms = _query_terms(query)
    ranges = sorted(_find_ranges(text, terms))
    out, pos = [], 0
    for s, e in ranges:
        if s < pos:  # 重叠区间跳过
            continue
        out.append(text[pos:s])
        out.append("【" + text[s:e] + "】")
        pos = e
    out.append(text[pos:])
    return "".join(out)


def highlighted_text(text: str, query: str):
    """返回带高亮的【全文】文本对象：tty+rich 时为 rich.Text（红色粗体），纯文本时用【】。

    仅用于 --full / -i / sk show 的整页展示；命中列表请用 highlighted_snippet。
    """
    if not text:
        return "" if _is_plain() else None
    if _is_plain():
        return _mark_plain(text, query)
    terms = _query_terms(query)
    from rich.text import Text
    t = Text(text)
    for s, e in _find_ranges(text, terms):
        t.stylize("bold red", s, e)
    return t


def highlighted_snippet(text: str, query: str, width: int = 90,
                        rich_out: bool | None = None):
    """命中列表用的【片段】：以首个命中为中心截取 ~width 字符并高亮关键词。

    两种模式统一只给片段（rich 红色粗体 / 纯文本【】），不再输出全文——
    检索是索引定位，全文交给 --full / -i / sk show。
    """
    if not text:
        return "" if (rich_out is not True and _is_plain()) else None
    if rich_out is None:
        rich_out = not _is_plain()
    if not rich_out:
        from .search import highlight as _hl
        return _hl(text, query, width=width)
    from rich.text import Text
    terms = _query_terms(query)
    ranges = _find_ranges(text, terms)
    flat = text.replace("\n", " ")
    if not ranges:
        frag = flat[:width]
        return Text(frag + ("…" if len(flat) > width else ""))
    s0, e0 = ranges[0]
    start = max(0, s0 - width // 2)
    end = min(len(flat), e0 + width // 2)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(flat) else ""
    t = Text(prefix + flat[start:end] + suffix)
    shift = start - len(prefix)
    for s, e in ranges:
        if start <= s and e <= end:
            t.stylize("bold red", s - shift, e - shift)
    return t


def render_search_table(rows: list, query: str, *, total: int | None = None,
                        offset: int = 0, limit: int | None = None) -> None:
    """命中列表：序号 | doc_id | 标题 | 页 | conf | 摘要（高亮）。

    页列口径：有原书页码标注显示 label（如 p.5），无标注显示 p.N*（扫描页序）。
    """
    if not rows:
        print("（无命中）")
        return

    def _page(r) -> str:
        label = None
        try:
            label = r["page_label"]
        except (KeyError, IndexError):
            label = None
        return label if label else f"p.{r['page_no']}*"

    if _is_plain():
        for i, r in enumerate(rows, 1 + offset):
            frag = highlighted_snippet(r["ocr_text"] or "", query)
            print(f"[{i}] doc {r['doc_id']}  {r['title']}  {_page(r)}  "
                  f"conf={r['ocr_conf']}")
            print(f"    {frag}")
    else:
        from rich.console import Console
        from rich.table import Table
        console = Console()
        table = Table(title=f"检索「{query}」", show_lines=False)
        for col, kw in (("#", dict(justify="right")),
                        ("doc_id", dict(justify="right")),
                        ("标题", {}), ("页", dict(justify="right")),
                        ("conf", dict(justify="right")), ("摘要", {})):
            table.add_column(col, **kw)
        for i, r in enumerate(rows, 1 + offset):
            table.add_row(str(i), str(r["doc_id"]), r["title"],
                          _page(r),
                          f"{r['ocr_conf']:.2f}" if r["ocr_conf"] is not None else "—",
                          highlighted_snippet(r["ocr_text"] or "", query))
        console.print(table)
    if any(_page(r).endswith("*") for r in rows):
        print("* = 扫描页序（未标注原书页码；sk pagelabel 可标注）")
    if total is not None and limit and offset + len(rows) < total:
        print(f"还有 {total - offset - len(rows)} 条命中，"
              f"加 --offset {offset + len(rows)} 查看下一页")


def render_search_grouped(rows: list[dict], query: str, *,
                          total: int | None = None, offset: int = 0,
                          limit: int | None = None) -> None:
    """默认检索视图：按文献聚合——每本一行（命中次数 + 页码 + 首个命中片段）。

    页码口径：有原书页码标注显示 label，无标注 p.N*（扫描页序）。
    看某本的逐页片段：sk search <库> <查询> --doc <doc_id>。
    """
    if not rows:
        print("（无命中）")
        return

    def _pages_str(pages: list[str]) -> str:
        head = ",".join(pages[:8])
        more = f" …共{len(pages)}页" if len(pages) > 8 else ""
        return f"第 {head} 页{more}" if head else ""

    def _frag(r) -> object:
        return highlighted_snippet(r.get("snippet") or "", query, width=46)

    if _is_plain():
        for i, r in enumerate(rows, 1 + offset):
            print(f"[{r['doc_id']:>3}] {r['title']}  "
                  f"命中 {r['hits']} 次  {_pages_str(r['pages'])}")
            print(f"      {_frag(r)}")
    else:
        from rich.console import Console
        from rich.table import Table
        from rich.text import Text
        console = Console()
        table = Table(title=f"检索「{query}」（按文献聚合）")
        for col, kw in (("doc_id", dict(justify="right")),
                        ("标题", {}), ("命中", dict(justify="right")),
                        ("页码", {}), ("片段", dict(ratio=1))):
            table.add_column(col, **kw)
        for r in rows:
            frag = _frag(r)
            if frag is None:
                frag = Text("")
            table.add_row(str(r["doc_id"]),
                          Text(r["title"], overflow="ellipsis", no_wrap=False),
                          f"{r['hits']} 次", _pages_str(r["pages"]),
                          frag)
        console.print(table)
    if any(str(p).endswith("*") for r in rows for p in r["pages"]):
        print("* = 扫描页序（未标注原书页码；sk pagelabel 可标注）")
    if total is not None and limit and offset + len(rows) < total:
        print(f"还有 {total - offset - len(rows)} 本命中文献，"
              f"--offset {offset + len(rows)} 看下一页")
    print("查看某本命中详情（逐页片段+高亮）：sk search <库> <查询> --doc <doc_id>")


def render_full_hit(row, citation: str, query: str) -> None:
    """--full / -i / show 的单条全文输出：分隔线 + 引用串头部 + 全文（高亮）。"""
    line = "─" * 60
    print(line)
    print(citation)
    print(line)
    body = highlighted_text(row["ocr_text"] or "", query)
    if _is_plain():
        print(body)
    else:
        from rich.console import Console
        Console().print(body)


def interactive_view(rows: list, citations: list[str], query: str) -> None:
    """-i 最简交互：输入序号看该条全文，回车/q 退出。不做 less 式分页器。"""
    print(f"共 {len(rows)} 条命中；输入序号查看全文（1-{len(rows)}），"
          "回车或 q 返回：")
    while True:
        try:
            sel = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if sel in ("", "q", "Q", "quit", "exit"):
            return
        if not sel.isdigit() or not (1 <= int(sel) <= len(rows)):
            print(f"请输入 1-{len(rows)} 之间的序号")
            continue
        render_full_hit(rows[int(sel) - 1], citations[int(sel) - 1], query)
