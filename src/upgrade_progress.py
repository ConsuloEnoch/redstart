"""Progress and time estimates for one verified, pre-migration snapshot."""
from __future__ import annotations

from contextlib import contextmanager
import math
import threading
import time

from .maintenance_progress import MaintenanceProgress
from .snapshot_verify import PARALLEL_CHECK_BYTES


class UpgradeProgress(MaintenanceProgress):
    """Count finished steps separately from byte throughput and estimated time."""

    phases = ("inventory", "prepare", "database", "originals", "verify",
              "integrity", "rehearse", "migrate", "indexes", "refresh")

    def __init__(self, notify=None, cancel=None, committing=None):
        self._publish = notify
        self.committing = committing
        self.sizes = {}
        self.rates = {}
        self._lock = threading.Lock()
        self._last = None
        super().__init__(len(self.phases), self._report if notify else None, cancel)

    def plan(self, **sizes):
        self.sizes.update(sizes)

    def begin_commit(self):
        self.check()
        if self.committing:
            self.committing()
        # The original database can change from here on. A late stop must not
        # interrupt a sequence of migrations or mark durable changes cancelled.
        self.cancel = None

    def _report(self, event):
        data = event["maintenance_detail"]
        seconds = time.monotonic() - self.step_started
        done, total = data["completed"], data["total"]
        step = None
        if 0 < done <= total and seconds >= 1:
            step = (total - done) * seconds / done
            if data["unit"] == "bytes":
                self.rates[self.phase] = done / seconds
        remaining = self._remaining(seconds, step)
        data["step_eta_seconds"] = math.ceil(step) if step else None
        data["eta_seconds"] = math.ceil(remaining) if remaining and remaining > 0 else None
        with self._lock:
            self._last = data
            self._publish(event)

    def _tick(self, *, final=False):
        # Keep the latest task snapshot accurate even when the page is
        # remounted during a long SQL statement. Never advance work on a timer.
        with self._lock:
            if self._last is None:
                return
            elapsed = round(time.monotonic() - self.started, 2)
            age = elapsed - self._last["elapsed"]
            if not final and age < 1:
                return
            detail = dict(self._last, elapsed=elapsed)
            for name in ("eta_seconds", "step_eta_seconds"):
                eta = self._last[name]
                detail[name] = math.ceil(eta - age) if not final and eta and eta > age else None
            self._publish({"maintenance_detail": detail})

    @contextmanager
    def live_clock(self):
        stopped = threading.Event()

        def run():
            while not stopped.wait(1):
                self._tick()

        clock = threading.Thread(target=run, name="upgrade-clock", daemon=True)
        clock.start()
        try:
            yield
        finally:
            stopped.set()
            clock.join()
            self._tick(final=True)

    def _remaining(self, seconds, step):
        # Forecast later passes from this run only. Packing SQLite, copying
        # already compressed scans and inflating a ZIP have quite different
        # costs. Replace the initial relative costs with each measured rate.
        if self.phase == "indexes":
            return step
        if self.phase == "migrate":
            return self.timings.get("rehearse", 0) - seconds
        if self.phase not in ("database", "originals", "verify", "integrity"):
            return None
        rate = self.rates.get("database") or self.rates.get("originals") or self.rates.get("verify")
        if not rate:
            return None
        db = self.sizes.get("database", 0)
        files = self.sizes.get("originals", 0)
        stored = self.sizes.get("stored", 0)
        # On the paired mixed-text/scan sample, read-back was roughly three
        # times as fast as compression. Discard that prior as soon as measured.
        read = self.rates.get("verify", 3 * rate if "database" in self.rates else rate)
        volume = self.sizes.get("verify", db + files)
        # Large image checks start when the database member has been read.
        # Account only for the time left after scanning the other members.
        overlap = max(0, volume - db) if db >= PARALLEL_CHECK_BYTES else 0
        costs = {
            "database": db / rate,
            "originals": (files - stored) / rate + stored / (3 * rate),
            "verify": volume / read,
            "integrity": max(0, db - overlap) / read,
        }
        current = costs[self.phase] - seconds if step is None else step
        if current < 0:
            return None
        return current + sum(costs[p] for p in self.phases[self.phases.index(self.phase) + 1:] if p in costs)
