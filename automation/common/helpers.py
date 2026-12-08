"""Small helpers shared by the suites."""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

import pytest

from morai_client import ApiError


def expect_error(call: Callable[[], Any], reason: str) -> ApiError:
    """Runs call and checks that it is refused with reason (short name: OUT_OF_RANGE, BUSY, ...)."""
    with pytest.raises(ApiError) as info:
        call()
    matched = info.value.reason_name == reason
    if info.value.record is not None:
        info.value.record.expected_refusal = matched
    assert matched, f"expected refusal {reason}, got {info.value.reason_name}"
    return info.value


def seconds(stamp: Optional[Dict[str, Any]]) -> float:
    """TimeStamp dict -> seconds. MessageToDict writes 64-bit integers as strings."""
    stamp = stamp or {}
    return int(stamp.get("seconds", 0)) + int(stamp.get("nanos", 0)) / 1e9


def stop_scenario(client) -> None:
    """Stops the scenario if it is playing or paused."""
    state = client.call("GetScenarioStatus").get("state", "")
    if state in ("SCENARIO_STATE_PLAYING", "SCENARIO_STATE_PAUSED"):
        client.call("ControlScenario", action="SCENARIO_ACTION_STOP")


def transform(x: float, y: float, z: float = 0.0, yaw: float = 0.0) -> Dict[str, Any]:
    """Transform dict for CreateEntity / SetEntityTransform: map frame, metres and degrees."""
    return {"location": {"x": x, "y": y, "z": z}, "rotation": {"x": 0.0, "y": 0.0, "z": yaw}}


def call_or_skip(call: Callable[[], Any], reason_text: str) -> Any:
    """Runs call; skips the test when the simulator answers UNAVAILABLE (no road data, no rendering)."""
    try:
        return call()
    except ApiError as e:
        if e.reason_name == "UNAVAILABLE":
            if e.record is not None:
                e.record.expected_refusal = True
            pytest.skip(f"{reason_text}: {e.message}")
        raise


def play_for(client, seconds: float) -> None:
    """Switches to SCENARIO_MODE_PLAY, starts, lets it run for `seconds` of real time. Stop it yourself."""
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
    client.call("ControlScenario", action="SCENARIO_ACTION_START")
    time.sleep(seconds)


def wait_ready(client, timeout: float = 120.0) -> Dict[str, Any]:
    """Polls GetScenarioStatus until ready (objects rebuilt); returns the status. Fails after timeout."""
    deadline = time.monotonic() + timeout
    while True:
        status = client.call("GetScenarioStatus")
        if status.get("ready"):
            return status
        assert time.monotonic() < deadline, f"not ready after {timeout:.0f} s"
        time.sleep(0.5)
