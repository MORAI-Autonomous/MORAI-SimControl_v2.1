"""Runs the tests against a running simulator and writes the reports.

    python run_all.py                       quick: every API, a few minutes (default)
    python run_all.py maps                  sweep: every map in the catalog
    python run_all.py objects               sweep: every object model (vehicles, pedestrians, obstacles, sensors)
    python run_all.py vehicles              sweep: one kind only (also pedestrians, obstacles, sensors)
    python run_all.py networks              sweep: every network template
    python run_all.py sweep                 all sweeps
    python run_all.py full                  quick + all sweeps (can take hours)
    python run_all.py maps --only "Sangam*" --limit 3   narrow a sweep
    python run_all.py quick -k entity       any pytest option passes through

Reports: one folder per run, results/<date-time>_<profile>/report.html (to read or attach) and
junit.xml (CI); the path is printed at the start and the end. The test suite opened is a copy of
fixtures/workspace/ in that folder (workspace/), so the repository files are never changed.
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Profile -> pytest -m expression (README "Profiles").
PROFILES = {
    "quick": "not sweep",
    "maps": "maps",
    "objects": "objects",
    "vehicles": "vehicles",
    "pedestrians": "pedestrians",
    "obstacles": "obstacles",
    "sensors": "sensors",
    "networks": "networks",
    "sweep": "sweep",
    "full": "",
}


def check_requirements() -> bool:
    """Says what to install when a package in requirements.txt is missing, instead of an ImportError."""
    if sys.version_info < (3, 8):
        print(f"Python 3.8 or newer is needed; this is {sys.version.split()[0]} ({sys.executable})")
        return False
    missing = [pkg for pkg, module in (("pytest", "pytest"), ("protobuf", "google.protobuf"))
               if importlib.util.find_spec(module.split(".")[0]) is None
               or importlib.util.find_spec(module) is None]
    if missing:
        print(f"missing packages: {', '.join(missing)}")
        print("install them for this Python:")
        print(f'  "{sys.executable}" -m pip install -r "{HERE / "requirements.txt"}"')
        return False
    return True


def main() -> int:
    if not check_requirements():
        return 4
    import pytest

    argv = sys.argv[1:]
    profile = "quick"
    if argv and argv[0] in PROFILES:
        profile = argv.pop(0)

    # One folder per run, so runs can be compared: results/<date-time>_<profile>/
    results = HERE / "results" / f"{time.strftime('%Y%m%d-%H%M%S')}_{profile}"
    results.mkdir(parents=True, exist_ok=True)
    args = ["--rootdir", str(HERE), "-c", str(HERE / "pytest.ini"),
            f"--junitxml={results / 'junit.xml'}", "-o", "junit_logging=no",
            f"--report-html={results / 'report.html'}",
            # The fixture workspace is copied here and the copy is opened (conftest.pytest_configure).
            f"--run-dir={results}",
            # anyio ships a pytest plugin these tests do not use; it only adds a deprecation warning.
            "-p", "no:anyio"]
    if PROFILES[profile]:
        args += ["-m", PROFILES[profile]]
    print(f"profile: {profile}" + (f"  (-m {PROFILES[profile]})" if PROFILES[profile] else ""))
    print(f"results: {results}")
    code = pytest.main(args + argv)
    print(f"results: {results}")
    return code


if __name__ == "__main__":
    sys.exit(main())
