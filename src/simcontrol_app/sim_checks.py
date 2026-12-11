"""Small checks run before SimControl starts driving something."""
from __future__ import annotations

from typing import Any, Callable, Dict

from simcontrol_app import stepper


def prepare_run(call: Callable[..., Dict[str, Any]], what: str) -> None:
    """In a client-stepping run, let SimControl do the stepping so `what` can move (see stepper.py)."""
    if stepper.STEPPER is not None:
        stepper.STEPPER.ensure(call, what)
