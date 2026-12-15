"""Freeze/crash diagnostics written straight to logs/simcontrol_trace.log (flushed per line, so the
lines survive a crash). Kept out of the on-screen log.

- slow main-loop steps (which step and how long)
- UI callbacks (sender and time) and mouse presses (where, which window): tells a click that was
  queued during a freeze from one made after it
- native crashes: faulthandler writes every thread's Python stack to logs/simcontrol_crash.log
"""
from __future__ import annotations

import faulthandler
import threading
import time
from pathlib import Path
from typing import Optional

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
_lock = threading.Lock()
_file = None
_crash_file = None


def start() -> None:
    global _file, _crash_file
    LOG_DIR.mkdir(exist_ok=True)
    _file = open(LOG_DIR / "simcontrol_trace.log", "a", encoding="utf-8")
    _crash_file = open(LOG_DIR / "simcontrol_crash.log", "a", encoding="utf-8")
    _crash_file.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} start\n")
    _crash_file.flush()
    faulthandler.enable(file=_crash_file, all_threads=True)
    write("start")


def write(text: str) -> None:
    if _file is None:
        return
    t = time.time()
    stamp = time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"
    with _lock:
        try:
            _file.write(f"{stamp} [{threading.current_thread().name}] {text}\n")
            _file.flush()
        except (OSError, ValueError):
            pass


class StepTimer:
    """Times the parts of one main-loop pass; report() writes them when the pass took too long."""

    def __init__(self, limit_s: float = 0.5) -> None:
        self.limit = limit_s
        self._t0 = self._last = 0.0
        self._parts: list = []

    def begin(self) -> None:
        self._t0 = self._last = time.perf_counter()
        self._parts = []

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self._parts.append((name, now - self._last))
        self._last = now

    def report(self) -> Optional[float]:
        total = time.perf_counter() - self._t0
        if total >= self.limit:
            parts = " ".join(f"{n}={d * 1000:.0f}ms" for n, d in self._parts if d >= 0.005)
            write(f"slow loop {total * 1000:.0f}ms: {parts}")
            return total
        return None
