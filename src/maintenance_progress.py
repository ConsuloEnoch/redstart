"""Progress for maintenance jobs. Units are exact within one named step."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager


class MaintenanceProgress:
    def __init__(self, steps, notify=None, cancel=None):
        self.steps = steps
        self.notify = notify
        self.cancel = cancel
        self.number = 0
        self.started = self.step_started = time.monotonic()
        self.sent = 0.0
        self.timings = {}

    def check(self):
        if self.cancel:
            self.cancel()

    def step(self, phase, message):
        self.check()
        now = time.monotonic()
        if self.number:
            self.timings[self.phase] = round(now - self.step_started, 3)
        self.step_started = now
        self.number += 1
        self.phase = phase
        self.message = message
        self.detail(message, force=True)

    def detail(self, message=None, completed=0, total=0, unit="", *, force=False):
        self.check()
        if not self.notify:
            return
        now = time.monotonic()
        if not force and now - self.sent < 0.15 and not (total and completed == total):
            return
        self.sent = now
        self.notify({
            "phase": self.phase, "message": message or self.message,
            "completed": self.number - 1, "total": self.steps,
            "maintenance_detail": {
                "completed": completed, "total": total, "unit": unit,
                "elapsed": round(now - self.started, 2),
            },
        })

    def finish(self):
        self.check()
        self.timings[self.phase] = round(time.monotonic() - self.step_started, 3)
        return self.timings


@contextmanager
def cancellable_sql(conn, cancel):
    """Interrupt a long VM scan without losing the caller's cancellation type."""
    if cancel is None:
        yield
        return
    interrupted = None

    def check():
        nonlocal interrupted
        try:
            cancel()
        except Exception as exc:
            interrupted = exc
            return 1
        return 0

    cancel()
    conn.set_progress_handler(check, 16384)
    try:
        yield
    except sqlite3.Error:
        if interrupted is not None:
            raise interrupted from None
        raise
    finally:
        conn.set_progress_handler(None, 0)
    if interrupted is not None:
        raise interrupted


def tune_verification(conn):
    """Bound the page cache and map only private, stable verification copies."""
    conn.execute("PRAGMA cache_size=-65536")
    conn.execute("PRAGMA mmap_size=2147418112")
