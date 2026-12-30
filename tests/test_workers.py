"""并发导入（--workers）与进度条宽度感知截断测试。

覆盖：
- 同一批输入，串行 ingest 与多引擎并发 ingest 的 pages 表结果完全一致；
- 并发路径下单页失败重试一次语义保留（FlakyEngine）；
- reocr 并发路径可用；
- 进度回调在并发路径下逐页触发（计数守恒）；
- disp_width / trunc_disp 按 CJK 双宽正确截断；
- _prewarm_jieba 把 jieba 的三行 print 吞掉，防止污染 rich Live display。
"""
from __future__ import annotations

import io
import shutil
import time
from pathlib import Path

import pytest

from src.cli_ui import disp_width, trunc_disp
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest, reocr
from src.ocr.base import PageResult
from src.ocr.mock import MockEngine
from src.ocr.pdf import _tmp_root


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _drop(library: Path, rel: str, content: str | bytes) -> Path:
    p = library / "consume" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


def _make_pdf(dst: Path, n_pages: int) -> None:
    """构造 n 页 PDF（先落 ASCII 临时路径再复制，绕开 mupdf 中文路径限制）。"""
    import pymupdf

    tmp = Path(__file__).resolve().parents[1] / ".tmp" / "workers_test.pdf"
    tmp.parent.mkdir(exist_ok=True)
    doc = pymupdf.open()
    for _ in range(n_pages):
        doc.new_page()
    doc.save(str(tmp))
    doc.close()
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(tmp, dst)


def _seed(lib: Path) -> None:
    """混合三类输入：图片 ×2 / 文本 ×1 / 多页 PDF ×1（共 8 页）。"""
    _drop(lib, "掃描本甲/頁1.jpg", b"img-1")
    _drop(lib, "掃描本甲/頁2.jpg", b"img-2")
    _drop(lib, "手抄本乙.md", "這是手抄文本。民國二十五年，關鍵史料。")
    _make_pdf(lib / "consume" / "多頁檔案.pdf", 5)


def _pages_snapshot(library: Path) -> list[tuple]:
    conn = connect(library / LIB_DB_NAME)
    rows = conn.execute(
        """SELECT document_id, page_no, ocr_text, ocr_conf, ocr_engine, ocr_status
           FROM pages ORDER BY document_id, page_no"""
    ).fetchall()
    conn.close()
    return [tuple(r) for r in rows]


class Rec:
    """最小进度记录器：只关心 page_done 计数。"""

    def __init__(self):
        self.pages = 0

    def start(self, *a, **k):
        pass

    def unit(self, *a, **k):
        pass

    def doc_pages(self, *a, **k):
        pass

    def note(self, *a, **k):
        pass

    def page_done(self):
        self.pages += 1


class FlakyEngine:
    """每个图片路径第一次调用必失败，重试成功——验证并发路径的重试语义。"""

    name = "flaky"

    def __init__(self):
        self.seen: set[str] = set()

    def ocr_image(self, image_path: str) -> PageResult:
        if image_path not in self.seen:
            self.seen.add(image_path)
            raise RuntimeError("flaky first attempt")
        return PageResult(text="重試成功文本", conf=0.9)


class PathReadingEngine:
    """真正打开渲染 PNG；MockEngine 会掩盖临时目录过早清理。"""

    name = "path-reader"

    def ocr_image(self, image_path: str) -> PageResult:
        time.sleep(0.03)
        data = Path(image_path).read_bytes()
        assert data.startswith(b"\x89PNG")
        return PageResult(text=Path(image_path).name, conf=1.0)


def test_parallel_equals_serial(tmp_path: Path):
    lib_serial = tmp_path / "串行库"
    lib_par = tmp_path / "并发库"
    for lib in (lib_serial, lib_par):
        conn, _ = init_library(lib)
        conn.close()
        _seed(lib)

    rec = Rec()
    ingest(lib_serial, MockEngine())
    summary = ingest(lib_par, MockEngine(), engines=[MockEngine(), MockEngine(),
                                                     MockEngine()], progress=rec)

    snap_serial = _pages_snapshot(lib_serial)
    snap_par = _pages_snapshot(lib_par)
    # 三种格式全部就位：2 图片页 + 1 文本页 + 5 PDF 页
    assert len(snap_serial) == 8
    assert snap_par == snap_serial
    assert all(r[5] == "done" for r in snap_par)
    # 并发路径逐页回调守恒
    assert rec.pages == 8
    assert summary["files_in"] == 4


def test_parallel_retry_semantics(library: Path):
    """单页 OCR 失败重试一次：FlakyEngine 首败重试成功，页仍为 done。"""
    _drop(library, "掃描本丙/頁1.jpg", b"img-a")
    _drop(library, "掃描本丙/頁2.jpg", b"img-b")
    ingest(library, FlakyEngine(),
           engines=[FlakyEngine(), FlakyEngine()])
    snap = _pages_snapshot(library)
    assert len(snap) == 2
    assert all(r[2] == "重試成功文本" and r[5] == "done" for r in snap)


@pytest.mark.parametrize("workers", [2, 4])
def test_parallel_pdf_keeps_rendered_paths_alive(tmp_path: Path, workers: int):
    lib = tmp_path / f"真实路径{workers}"
    conn, _ = init_library(lib)
    conn.close()
    _make_pdf(lib / "consume" / "六頁.pdf", 6)
    before = {p for p in _tmp_root().glob("skb_pdf_*") if p.is_dir()}
    engines = [PathReadingEngine() for _ in range(workers)]
    summary = ingest(lib, engines[0], engines=engines)
    snap = _pages_snapshot(lib)
    assert len(snap) == 6
    assert all(r[5] == "done" for r in snap)
    assert summary["failed_pages"] == 0
    assert summary["processed"] == 6
    after = {p for p in _tmp_root().glob("skb_pdf_*") if p.is_dir()}
    assert after == before


def test_parallel_permanent_failure_isolated(library: Path):
    """重试仍失败 → 该页标记 failed，不中断批次（文本页仍正常成页）。"""

    class AlwaysFail:
        name = "always-fail"

        def ocr_image(self, image_path: str) -> PageResult:
            raise RuntimeError("boom")

    _drop(library, "掃描本丁/頁1.jpg", b"img-x")
    _drop(library, "手抄本丁.md", "文本頁不應受OCR失敗影響")
    summary = ingest(library, AlwaysFail(), engines=[AlwaysFail(), AlwaysFail()])
    snap = _pages_snapshot(library)
    by_engine = {r[4]: r[5] for r in snap}
    assert by_engine["text-import"] == "done"    # 文本页不受影响
    assert by_engine["always-fail"] == "failed"  # 图片页失败被隔离
    assert summary["failed_pages"] == 1


def test_parallel_reocr(library: Path):
    _make_pdf(library / "consume" / "掃描本戊.pdf", 3)
    ingest(library, MockEngine())
    reocr(library, MockEngine(), engines=[MockEngine(), MockEngine()])
    snap = _pages_snapshot(library)
    assert len(snap) == 3
    assert all(r[5] == "done" and r[4] == "mock-1" for r in snap)


# ---------- 协作式取消（M4-E）：串行与并发同语义 ----------

class CountingFlag:
    """由「已处理页数」驱动的取消旗标：到第 ``n`` 页时置位。

    这样取消**必然发生在中途**——直接用一个开跑前就置位的旗标来测，
    什么路径都会「立刻返回」，等于什么都没验证。
    """

    def __init__(self, n: int):
        self.n = n
        self.seen = 0
        self.asked = 0

    def __call__(self) -> bool:
        self.asked += 1
        return self.seen >= self.n


class CountingEngine:
    """每次调用推进 ``flag.seen``（旗标据此在**中途**置位）。

    **不抛异常**：取消是协作式的，worker 允许做完「已派发到手上」的页
    （串行是当前页、并发是 work_q 里排队的 + 各 worker 手上的），
    把它定义成错误就会与产品语义打架 —— 这里只负责推进计数。
    """

    name = "counting"

    def __init__(self, flag: CountingFlag):
        self.flag = flag

    def ocr_image(self, image_path: str) -> PageResult:
        self.flag.seen += 1
        return PageResult(text=f"頁{self.flag.seen}文本", conf=0.8)


def _status_counts(library: Path) -> dict:
    conn = connect(library / LIB_DB_NAME)
    rows = conn.execute(
        "SELECT ocr_status, COUNT(*) c FROM pages GROUP BY ocr_status"
    ).fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


@pytest.mark.parametrize("workers", [1, 2], ids=["serial", "parallel"])
def test_cancel_keeps_done_pages_and_rest_pending(tmp_path: Path, workers: int):
    """取消语义（串行/并发同一套断言）：已落库页保留、剩余页回 pending、无假失败。

    用**单个 8 页 PDF** 而非 ``_seed`` 的混合单元：取消会 break 出单元循环，
    多单元输入下后续单元压根不会入库，断言「剩余页 pending」就无从谈起。
    单文档才让「已处理 N 页 / 剩 M 页」这对断言有确定含义。

    ``done`` 用区间断言而非等号：并发路径下「已派发」的页会跑完，
    界于「刚好 N 页」与「N + 队列深度 + worker 数」之间。
    """
    lib = tmp_path / f"取消{workers}"
    conn, _ = init_library(lib)
    conn.close()
    _make_pdf(lib / "consume" / "八頁檔.pdf", 8)

    flag = CountingFlag(n=3)        # 处理满 3 页后置位
    engine = CountingEngine(flag)
    prog = Rec()
    summary = ingest(lib, engine, engines=[engine] * workers if workers > 1 else None,
                     progress=prog, should_cancel=flag)

    assert summary.get("cancelled") is True, "取消后 summary 必须带 cancelled 标记"
    counts = _status_counts(lib)
    done, pending = counts.get("done", 0), counts.get("pending", 0)
    assert counts.get("failed", 0) == 0, f"取消产生了假失败页：{counts}"
    assert 3 <= done <= 3 + 2 * workers, f"已落库页数越界（页级精确）：{counts}"
    assert done + pending == 8, f"取消不许丢页（done+pending 应等于总页数）：{counts}"
    assert prog.pages == done, "进度回调应与实际落库页数一致"

    # 续传：不再取消，重跑应当把剩下的页做完
    ingest(lib, MockEngine(), engines=[MockEngine()] * workers if workers > 1 else None,
           should_cancel=CountingFlag(n=10_000))
    after = _status_counts(lib)
    assert after.get("done") == 8, f"重跑应续传完成全部 8 页：{after}"
    assert after.get("pending", 0) == 0


def test_cancel_before_start_is_noop(tmp_path: Path):
    """开跑前就取消：一页都不碰，也不留 cancelled 之外的副作用。"""
    lib = tmp_path / "未开跑"
    conn, _ = init_library(lib)
    conn.close()
    _seed(lib)

    summary = ingest(lib, MockEngine(), should_cancel=lambda: True)
    assert summary.get("cancelled") is True
    counts = _status_counts(lib)
    # 单元循环第一个单元开头就退出 → 连文件都没入库（无 pages 行）
    assert counts.get("done", 0) == 0
    assert summary["files_in"] == 0


def test_no_cancel_no_marker(tmp_path: Path):
    """没取消时 summary 不许出现 cancelled 键（免得界面误报「已取消」）。"""
    lib = tmp_path / "正常"
    conn, _ = init_library(lib)
    conn.close()
    _seed(lib)
    summary = ingest(lib, MockEngine(), engines=[MockEngine(), MockEngine()],
                     should_cancel=lambda: False)
    assert "cancelled" not in summary
    assert _status_counts(lib).get("done") == 8


def test_parallel_cancel_does_not_deadlock(library: Path, tmp_path: Path):
    """并发取消必须有界返回 —— 这是 M4-E 要解决的核心风险（旧实现会永久阻塞）。

    用一个「慢引擎」把 worker 拖住，再取消：主线程收数循环靠超时轮询跳出，
    不会傻等 ``len(tasks)`` 个结果。
    """
    import threading
    import time as _time

    started = threading.Event()
    cancelled = threading.Event()

    class SlowEngine:
        name = "slow"

        def ocr_image(self, image_path: str) -> PageResult:
            started.set()
            _time.sleep(0.05)
            return PageResult(text="慢", conf=0.5)

    lib = tmp_path / "不死锁"
    conn, _ = init_library(lib)
    conn.close()
    _drop(lib, "慢速本/頁1.jpg", b"a")
    _drop(lib, "慢速本/頁2.jpg", b"b")
    _drop(lib, "慢速本/頁3.jpg", b"c")
    _drop(lib, "慢速本/頁4.jpg", b"d")

    def request_cancel():
        if started.wait(4):
            cancelled.set()

    interrupter = threading.Thread(target=request_cancel, daemon=True)
    interrupter.start()
    t0 = _time.time()
    try:
        report = ingest(lib, SlowEngine(), engines=[SlowEngine(), SlowEngine()],
                        should_cancel=cancelled.is_set)
    finally:
        interrupter.join(timeout=4)
    elapsed = _time.time() - t0
    # 4 页 × 50ms 串行上界约 0.2s；死锁的话这里会一直挂到 pytest 超时
    assert elapsed < 5, f"并发取消失败：耗时 {elapsed:.1f}s，疑似阻塞"
    assert report["cancelled"] and started.is_set()
    after = _status_counts(lib)
    assert after.get("failed", 0) == 0, f"取消不该产生失败页：{after}"
    assert after.get("pending", 0) + after.get("done", 0) == 4


# ---------- 宽度感知截断（进度条防重复打印的核心） ----------

def test_disp_width():
    assert disp_width("abc") == 3
    assert disp_width("史料") == 4      # CJK 双宽
    assert disp_width("史料abc") == 7
    assert disp_width("") == 0


def test_trunc_disp_short_untouched():
    assert trunc_disp("短標題", 20) == "短標題"
    assert trunc_disp("", 10) == ""


def test_trunc_disp_cjk_boundary():
    s = trunc_disp("華北農業試驗場成立大會記錄彙編全書", 12)
    assert s.endswith("…")
    assert disp_width(s) <= 12
    # 12 列可用 = 11 列内容 + 1 列省略号 → 5 个汉字（第 6 个会到 12 列，超预算）
    assert s == "華北農業試…"
    # 混排：3 汉字(6) + 1 省略号 = 7 ≤ 8
    assert trunc_disp("漢字abc漢字", 8) == "漢字abc…"


def test_trunc_disp_long_title_no_wrap():
    """Z-Library 式长标题（>120 列）截断后必定落入终端宽度内——不再叠行。"""
    long_title = "晚清上海社会的变迁：清末民初上海城市景观与市民生活的历史考察及其社会文化史研究（修订增补本）" * 2
    out = trunc_disp(long_title, 119)
    assert disp_width(out) <= 119
    assert out.endswith("…")


# ---------- jieba prewarm：必须吞掉污染 rich 进度条的三行 print ----------

def test_prewarm_jieba_swallows_loading_messages(capsys, caplog):
    """验证 _quiet_jieba 接管后，jieba logger 静默（不再有 handler/propagate）。

    截图中"进度条重复打印"的根因：jieba 的 default_logger 在 import 时
    强制 setLevel(DEBUG) + addHandler(log_console)——只调 setLevel(ERROR)
    会被它自身覆盖回 DEBUG，handler 仍在 → dict 加载的四次 DEBUG 消息写到
    stderr，与 rich stdout 进度行交错显示，视觉上像"进度条重复"。

    quiet_jieba 必须把 handlers 清空、propagate 关掉、setLevel 锁住——三重防御。
    """
    import logging
    from src import log as sklog

    sklog._quiet_jieba()
    import jieba
    jl = jieba.default_logger
    # 接管后：handler 为空、propagate 关、level ERROR、setLevel 已被锁
    assert jl.handlers == [], "jieba 自加 handler 未被清空"
    assert jl.propagate is False, "jieba 仍会向 root 传播日志"
    assert jl.level >= logging.ERROR, f"jieba logger level 应 ≥ ERROR，实际 {jl.level}"
    assert getattr(jl, "_sklevel_locked", False), "setLevel 锁未生效"

    # 即便再偷偷加 DEBUG handler 也应无输出（level 被锁 + handlers 应已被清）
    captured = io.StringIO()
    jl.addHandler(logging.StreamHandler(captured))
    from src.textnorm import prepare_for_index
    prepare_for_index("prewarm-quiet")
    assert captured.getvalue() == "", \
        f"quiet 后 jieba 仍漏出：{captured.getvalue()!r}"
    out, err = capsys.readouterr()
    assert "Loading" not in out and "Loading" not in err, \
        f"jieba 状态行漏到终端: stdout={out!r} stderr={err!r}"
