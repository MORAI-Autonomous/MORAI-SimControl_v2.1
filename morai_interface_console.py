from __future__ import annotations

from pathlib import Path
import sys

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from morai_interface_console_main import main


_LEGACY_NOTICE = (
    "[legacy] MORAI Interface Console is the previous GUI and gets no new features. "
    "Use MORAI SimControl instead: python morai_simcontrol.py"
)


if __name__ == "__main__":
    print(_LEGACY_NOTICE, file=sys.stderr)
    main()
