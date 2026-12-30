"""日志：文件日志（<库>/logs/sk-YYYYMMDD.log）+ 控制台级别控制。

- 控制台默认安静（WARNING 以上），`sk -v ...` 提升到 DEBUG。
- 文件日志固定 INFO 起步，记录引擎初始化/入库/OCR/检索/备份等关键节点，便于 debug。
- PaddleOCR/Paddle 的底层输出降级（GLOG + paddle/paddlex logger 至 ERROR），
  既不冲乱 CLI 进度条，异常信息也不会丢。
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

LOGGER_NAME = "sk"


def setup_logging(library: str | Path | None = None, *,
                  verbose: bool = False) -> Path | None:
    """初始化 sk 日志；返回文件日志路径（无库则为 None）。幂等。"""
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                            datefmt="%H:%M:%S")

    ch = logging.StreamHandler()
    ch.setLevel(logging.DEBUG if verbose else logging.WARNING)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    log_file = None
    if library is not None:
        log_dir = Path(library) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"sk-{datetime.now():%Y%m%d}.log"
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(logging.INFO)
        fh.setFormatter(fmt)
        logger.addHandler(fh)

    quiet_third_party()
    return log_file


def quiet_third_party() -> None:
    """压低第三方库的终端输出（异常仍可见），防止冲乱 rich 进度条。

    - paddle/paddlex/paddleocr：logging 至 ERROR（保留异常）；GLOG 只留 ERROR+
    - jieba：见 _quiet_jieba()。它会在 import 时把自己的 logger 强制 setLevel(DEBUG)
      并 addHandler(log_console)，只调 setLevel(ERROR) 会被它自身覆盖回 DEBUG，
      handler 仍然在 → DEBUG 消息照样打到 stderr，与 rich 进度条交错显示污染体验。
      处理：接管 default_logger，清掉其自带的 handler，propagate=False，再
      monkey-patch setLevel 让它不能再被设为 DEBUG（锁在 ERROR 静默）。
    - v0.3 新依赖（onnxruntime/fastembed/urllib3/httpx）：普通 setLevel(ERROR)
      即够——它们没有 jieba 式"import 时 addHandler + 锁 DEBUG"的行为。
    """
    os.environ.setdefault("GLOG_minloglevel", "2")
    for name in ("paddle", "paddlex", "paddleocr",
                 "onnxruntime", "fastembed", "urllib3", "httpx"):
        logging.getLogger(name).setLevel(logging.ERROR)
    _quiet_jieba()


def _quiet_jieba() -> None:
    """接管 jieba 自带 logger：清 handler、锁 level、阻止向上传播。

    用户截图里"进度条重复打印"的根因：jieba 首次 dict 加载时四次
    default_logger.debug(...) 写到 stderr，与 rich 进度条 stdout 行交错显示——
    视觉上像"rich 被污染重复刷行"。修法是把这四次 DEBUG 静默。
    """
    try:
        import jieba  # 已 import 则直接取；未 import 则触发并立即接管
    except Exception:
        return
    jl = getattr(jieba, "default_logger", None)
    if jl is None:
        return
    jl.handlers.clear()         # 移除 jieba 自加的 log_console handler
    jl.propagate = False        # 不传到 root logger
    jl.setLevel(logging.ERROR)
    # 锁住 setLevel：jieba 后续若 setLevel(DEBUG) 也无效，但允许 ≥ERROR 的回退
    if not getattr(jl, "_sklevel_locked", False):
        _original = jl.setLevel
        def _locked_setLevel(level, _orig=_original):  # 闭包保留原方法
            # 只接受 WARNING/ERROR/CRITICAL/FATAL/NOTSET：屏蔽 DEBUG/INFO 复活
            if level >= logging.WARNING or level == logging.NOTSET:
                _orig(level)
        jl.setLevel = _locked_setLevel  # type: ignore[assignment]
        jl._sklevel_locked = True        # 标记已锁，避免多次 quiet 时层层套娃
        jl._sklevel_original = _original  # 供测试还原用


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)
