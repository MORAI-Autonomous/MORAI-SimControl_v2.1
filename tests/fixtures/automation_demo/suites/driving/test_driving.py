import time

import pytest


def log(*lines):
    print("[준비]\n  GetScenarioStatus                OK   1ms")
    print("[테스트]")
    for line in lines:
        print("  " + line)
    time.sleep(0.6)


def test_manual_control_basic():
    log("ManualControl  OK  3ms", "  요청 entity_id = Car_1, throttle = 0.5")


def test_handover_keeps_speed():
    log("SetEntitySettings  OK  12ms", "GetEntityState  OK  1ms", "  응답 speed_kmh = 0.0")
    speed = 0.0
    assert speed >= 20.0, f"speed {speed} km/h after handover, expected >= 20"


def test_set_gear_reverse():
    log("SetGear  거절 WRONG_MODE (기대)  4ms",
        "  사유 WRONG_MODE - control source is None; network driving needs ExternalAD")


@pytest.mark.parametrize("route", ["short", "long with spaces"])
def test_route_reaches_goal(route):
    log(f"SetRoute  OK  8ms", f"  요청 route = {route}")
    assert route == "short", f"vehicle stopped 35.2 m before the goal ({route})"


def test_brake_stops():
    log("ManualControl  OK  2ms", "  요청 brake = 1.0")
