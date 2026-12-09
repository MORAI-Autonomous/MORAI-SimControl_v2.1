from __future__ import annotations

import argparse
from typing import Dict

from demo import DemoSession, ScenarioStatus
from demo.simulation_control_config import DEFAULT_CONFIG_PATH


_SCENARIO_STATE_NAMES: Dict[int, str] = {
    1: "PLAY",
    2: "PAUSE",
    3: "STOP",
    4: "COMPLETED",
}

_COMMAND_HELP = """
Scenario controls
  play, p       Play scenario
  pause, a      Pause scenario
  stop, s       Stop scenario
  previous, b   Select previous scenario
  next, n       Select next scenario
  status, i     Get current scenario status
  help, h       Show this help
  quit, q       Close the session
""".strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Load a MORAI suite and control its scenarios.",
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help=f"Configuration JSON path (default: {DEFAULT_CONFIG_PATH})",
    )
    return parser


def _format_status(status: ScenarioStatus) -> str:
    state = _SCENARIO_STATE_NAMES.get(status.state, f"UNKNOWN({status.state})")
    return state if not status.name else f"{state} ({status.name})"


def _execute_command(session: DemoSession, command: str, scenario_name: str) -> bool:
    normalized = command.strip().lower()
    if normalized in ("quit", "q", "exit"):
        return False
    if normalized in ("help", "h", "?"):
        print(_COMMAND_HELP)
        return True
    if normalized in ("status", "i"):
        print(f"[STATUS] {_format_status(session.get_scenario_status())}")
        return True

    actions = {
        "play": session.play,
        "p": session.play,
        "pause": session.pause,
        "a": session.pause,
        "stop": session.stop,
        "s": session.stop,
        "previous": session.previous,
        "prev": session.previous,
        "b": session.previous,
        "next": session.next,
        "n": session.next,
    }
    action = actions.get(normalized)
    if action is None:
        print(f"[WARN] Unknown command: {command!r}. Enter 'help' to see commands.")
        return True

    action(scenario_name)
    print(f"[OK] {normalized} command accepted")
    return True
