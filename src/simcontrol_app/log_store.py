from __future__ import annotations

"""Thread-safe log entries for the log drawer.

Any thread calls add(); the UI reads with since() once per frame and keeps its own view.
Entries live in memory only, capped at MAX_ENTRIES.
"""

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Tuple

MAX_ENTRIES = 5000
LEVELS = ("INFO", "WARN", "ERROR")


@dataclass(frozen=True)
class LogEntry:
    seq: int
    stamp: str
    level: str
    source: str
    text: str


_lock = threading.Lock()
_entries: Deque[LogEntry] = deque(maxlen=MAX_ENTRIES)
_next_seq = 1


def add(level: str, source: str, text: str) -> None:
    global _next_seq
    level = level.upper()
    if level not in LEVELS:
        level = "INFO"
    now = time.time()
    stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}"
    with _lock:
        _entries.append(LogEntry(_next_seq, stamp, level, source, text))
        _next_seq += 1


def info(source: str, text: str) -> None:
    add("INFO", source, text)


def warn(source: str, text: str) -> None:
    add("WARN", source, text)


def error(source: str, text: str) -> None:
    add("ERROR", source, text)


def since(seq: int) -> List[LogEntry]:
    """Entries with a sequence number greater than seq, oldest first."""
    with _lock:
        return [e for e in _entries if e.seq > seq]


def snapshot() -> Tuple[List[LogEntry], List[str]]:
    """All entries and the sources seen, for rebuilding a filtered view."""
    with _lock:
        entries = list(_entries)
    sources = sorted({e.source for e in entries})
    return entries, sources


def clear() -> None:
    with _lock:
        _entries.clear()
