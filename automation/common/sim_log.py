"""The simulator's own log, read per test: what it wrote while the test ran.

An API answer can be fine while the simulator logged an ensure, an error or a warning (a missing data
table, an invalid vehicle size). Each test reads the lines added to the log during it; the report
shows them under the test, and an ensure, a fatal error or a failed assertion fails the test.

Works when the simulator runs on this PC and writes the log file given by --sim-log (default: the
editor's Saved/Logs/MoraiSimulator.log of this project). Note that an ensure fires once per process:
only the first test that reaches it sees it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple


def project_root() -> Optional[Path]:
    """The simulator project these tests sit in (the folder with a .uproject), or None when they run
    from a copy outside it, such as the SimControl repository."""
    for folder in Path(__file__).resolve().parents:
        if any(folder.glob("*.uproject")):
            return folder
    return None


_ROOT = project_root()
DEFAULT_LOG = _ROOT / "Saved" / "Logs" / "MoraiSimulator.log" if _ROOT else None

SEVERE = ("Ensure condition failed", "Fatal error", "Assertion failed", "LogOutputDevice: Error:")
_PREFIX = re.compile(r"^\[[^\]]*\]\[[^\]]*\]")  # [2026.11.11-06.14.27:619][802]
MAX_LINES = 40

# Lines every test produces and that say nothing about the test: left out of the report.
IGNORE = (
    "No files found in directory:",   # empty UserDefineTemplate folder, logged on every mode switch
    "No thread to stop",              # simulation ticker stopping when nothing runs
)


def resolve(option: str) -> Optional[Path]:
    """--sim-log: "" for the default, "none" to switch the check off, else a path."""
    if option.lower() == "none":
        return None
    path = Path(option) if option else DEFAULT_LOG
    return path if path and path.exists() else None


def size(path: Optional[Path]) -> int:
    try:
        return path.stat().st_size if path else 0
    except OSError:
        return 0


def read_since(path: Optional[Path], offset: int) -> List[Tuple[str, str]]:
    """(level, line) of the error and warning lines written after offset; level is 심각 / 오류 / 경고.
    A log smaller than offset was started again (the simulator restarted): read it from the start."""
    if path is None:
        return []
    try:
        with path.open("rb") as f:
            end = f.seek(0, 2)
            f.seek(offset if offset <= end else 0)
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    found: List[Tuple[str, str]] = []
    seen = set()
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = _PREFIX.sub("", raw).strip()
        if any(s in raw for s in SEVERE):
            level = "심각"
            # An ensure's message is on the next line.
            if "Ensure condition failed" in raw and i + 1 < len(lines) and not lines[i + 1].startswith("["):
                line += " — " + lines[i + 1].strip()
        elif "Error:" in raw:
            level = "오류"
        elif "Warning:" in raw:
            level = "경고"
        else:
            continue
        if line in seen or any(i in raw for i in IGNORE):
            continue
        seen.add(line)
        found.append((level, line))
    return found
