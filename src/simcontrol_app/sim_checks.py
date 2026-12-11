"""Small checks run before SimControl starts driving something."""
from __future__ import annotations

from typing import Any, Callable, Dict

from simcontrol_app import stepper


def prepare_run(call: Callable[..., Dict[str, Any]], what: str) -> None:
    """In a client-stepping run, let SimControl do the stepping so `what` can move (see stepper.py)."""
    if stepper.STEPPER is not None:
        stepper.STEPPER.ensure(call, what)


def wait_until_playing(call: Callable[..., Dict[str, Any]], stop: Any, on_wait: Callable[[], None]) -> bool:
    """Block until the scenario plays (True) or `stop` (an Event) is set (False). on_wait runs once if it has
    to wait, so a function can be armed first and the scenario started afterwards."""
    import time
    waited = False
    while not stop.is_set():
        try:
            if call("GetScenarioStatus").get("state") == "SCENARIO_STATE_PLAYING":
                return True
        except Exception:
            pass
        if not waited:
            waited = True
            on_wait()
        time.sleep(0.3)
    return False
