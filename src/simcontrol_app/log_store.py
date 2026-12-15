from __future__ import annotations

"""Thread-safe log entries for the log drawer.

Any thread calls add(); the UI reads with since() once per frame and keeps its own view.
Entries live in memory, capped at MAX_ENTRIES, and are also appended to one file per run under
logs/ (simcontrol_YYYYMMDD_HHMMSS.log); the newest KEEP_FILES files are kept.
"""

import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, List, Optional, TextIO, Tuple

MAX_ENTRIES = 5000
KEEP_FILES = 20
LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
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
_file: Optional[TextIO] = None
_file_failed = False


def file_path() -> Optional[Path]:
    """This run's log file, or None before the first entry or when it could not be opened."""
    return Path(_file.name) if _file is not None else None


def _open_file() -> None:
    # Called under _lock on the first entry; a failure turns file output off for the run
    global _file, _file_failed
    try:
        LOG_DIR.mkdir(exist_ok=True)
        old = sorted(LOG_DIR.glob("simcontrol_2*.log"))
        for stale in old[:max(0, len(old) - (KEEP_FILES - 1))]:
            try:
                stale.unlink()
            except OSError:
                pass
        name = time.strftime("simcontrol_%Y%m%d_%H%M%S.log")
        _file = open(LOG_DIR / name, "a", encoding="utf-8")
    except OSError:
        _file_failed = True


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
        if _file is None and not _file_failed:
            _open_file()
        if _file is not None:
            try:
                day = time.strftime("%Y-%m-%d ", time.localtime(now))
                _file.write(f"{day}{stamp}\t{level}\t{source}\t{text}\n")
                _file.flush()
            except OSError:
                pass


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
    """Clears the drawer only; the run's log file keeps everything."""
    with _lock:
        _entries.clear()
