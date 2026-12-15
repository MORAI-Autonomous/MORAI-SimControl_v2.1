from __future__ import annotations

from pathlib import Path
import sys

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from simulation_control_gui_main import main


_LEGACY_NOTICE = (
    "[legacy] MORAI Simulation Control is the previous GUI and gets no new features. "
    "Use MORAI SimControl instead: python morai_simcontrol.py"
)


if __name__ == "__main__":
    print(_LEGACY_NOTICE, file=sys.stderr)
    raise SystemExit(main())
