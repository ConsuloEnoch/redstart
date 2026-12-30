"""导入规模预估与硬件条件提醒（--dry-run 增强）。

- 页数/体积预估来自 jobs.preflight（与 ingest 共用 scan_plan，口径一致）。
- 单页速度优先用本库 ingest_log 的实测均值（近 100 页，按设备分），
  无实测时用默认经验值（GPU 1.0s/页，CPU 4.0s/页）。
- 硬件提醒：磁盘剩余 vs 预计新增体积、可用内存、GPU 检测结果。
"""
from __future__ import annotations

import ctypes
import shutil
from pathlib import Path

from .db import LIB_DB_NAME, connect
from .jobs import PreflightReport, preflight

DEFAULT_SPEED_MS = {"gpu": 1000, "cpu": 4000}  # 默认经验值/页
RAM_WARN_BYTES = 2 * 1024 ** 3                   # 可用内存 < 2GB 提醒
DISK_MARGIN = 1.2                                # 磁盘余量系数


def workload_range(*, copy_bytes: int, text_pages: int, ocr_pages: int,
                   device: str = 'cpu', include_load: bool = True) -> dict:
    """纯计算的冷启动参考区间，不加载模型、不伪装为校准实测。

    当前串行管线：复制 + 文本解析 + OCR，模型加载只在总计中计一次。
    不包含首次权重下载、网络排队、向量化和库内独立续传。
    新提供者的精确配置/格式分组校准在共用模型检查点接入。
    """
    if device not in {'cpu', 'gpu'} or any(value < 0 for value in (copy_bytes, text_pages, ocr_pages)):
        raise ValueError('预估工作量或设备无效')
    copy_min, copy_max = copy_bytes / (200 * 1024**2), copy_bytes / (20 * 1024**2)
    reference = DEFAULT_SPEED_MS[device] / 1000
    low = copy_min + text_pages * .005 + ocr_pages * reference * .5
    high = copy_max + text_pages * .2 + ocr_pages * reference * 5
    if include_load and (copy_bytes or text_pages or ocr_pages):
        # 任务启动、首次分词／索引及数据库收尾，不冒充亚秒级端到端时间。
        low += 2
        high += 15
    if ocr_pages and include_load:
        low += 15
        high += 180
    return {'min_seconds': low, 'max_seconds': high, 'calibrated': False}


def _measured_speed_ms(library: Path, device: str) -> tuple[float | None, int]:
    """从 ingest_log 取近 100 页的实测单页耗时均值（按设备过滤）。"""
    conn = connect(library / LIB_DB_NAME)
    try:
        pattern = "%gpu%" if device == "gpu" else None
        if pattern:
            row = conn.execute(
                """SELECT AVG(elapsed_ms) a, COUNT(*) n FROM (
                       SELECT elapsed_ms FROM ingest_log
                       WHERE action='ingest' AND detail LIKE 'page % done'
                         AND engine LIKE ?
                       ORDER BY id DESC LIMIT 100)""",
                (pattern,),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT AVG(elapsed_ms) a, COUNT(*) n FROM (
                       SELECT elapsed_ms FROM ingest_log
                       WHERE action='ingest' AND detail LIKE 'page % done'
                         AND engine NOT LIKE '%gpu%' AND engine NOT LIKE 'text-import%'
                       ORDER BY id DESC LIMIT 100)"""
            ).fetchone()
        if row and row["n"] >= 5:  # 样本太少不用实测值
            return float(row["a"]), int(row["n"])
    finally:
        conn.close()
    return None, 0


def _free_ram_bytes() -> int | None:
    try:
        class MEMSTAT(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMSTAT()
        st.dwLength = ctypes.sizeof(MEMSTAT)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return int(st.ullAvailPhys)
    except Exception:
        return None


def estimate(library: str | Path, device: str = "auto", *,
             on_file=None) -> dict:
    """返回预估报告 dict（预检 + 耗时 + 硬件 + 提醒）。"""
    library = Path(library)
    rep: PreflightReport = preflight(library, on_file=on_file)

    from .ocr.ppocr import _detect_device
    gpu_available = _detect_device() == "gpu"
    dev = "gpu" if (device in ("auto", "gpu") and gpu_available) else "cpu"

    measured, samples = _measured_speed_ms(library, dev)
    speed_ms = measured if measured else DEFAULT_SPEED_MS[dev]
    est_seconds = (rep.est_pages + rep.pending_pages) * speed_ms / 1000

    disk_free = shutil.disk_usage(library).free
    ram_free = _free_ram_bytes()

    warnings: list[str] = []
    if rep.new_bytes and disk_free < rep.new_bytes * DISK_MARGIN:
        warnings.append(
            f"磁盘空间紧张：剩余 {disk_free / 1024**3:.1f}GB，"
            f"预计新增原件 {rep.new_bytes / 1024**3:.1f}GB（×{DISK_MARGIN} 余量不足）")
    if ram_free is not None and ram_free < RAM_WARN_BYTES:
        warnings.append(f"可用内存偏低：{ram_free / 1024**3:.1f}GB < 2GB，大批量 OCR 建议先释放内存")
    if not gpu_available and rep.est_pages > 100:
        warnings.append("未检测到 GPU：CPU 模式约 4s/页，大批量建议装 paddlepaddle-gpu 提速 5–10 倍")
    if rep.est_pages > 500:
        warnings.append(f"页数较多（约 {rep.est_pages} 页）：建议分批导入，Ctrl+C 中断可随时续传")

    return {
        "preflight": rep,
        "device": dev,
        "gpu_available": gpu_available,
        "speed_ms_per_page": speed_ms,
        "speed_measured": measured is not None,
        "speed_samples": samples,
        "est_seconds": est_seconds,
        "disk_free": disk_free,
        "ram_free": ram_free,
        "warnings": warnings,
    }


def fmt_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} 秒"
    m, s = divmod(s, 60)
    if m < 60:
        return f"约 {m} 分 {s} 秒"
    h, m = divmod(m, 60)
    return f"约 {h} 小时 {m} 分"
