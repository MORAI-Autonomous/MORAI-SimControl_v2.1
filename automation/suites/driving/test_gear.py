"""Gears: SetGear (0x0104000B), MSVM-3210.

Rules from SetGearRequest in entity_control.proto and AutomationApi.md 5.7. Same vehicles as
ManualControl (test_manual_control.py): made while playing, so temporary and gone after the stop. The
speed test needs a free, straight, flat road at the spot with about 30 m of room east.

Whether the vehicle then stays in reverse and backs up is not asserted here: a vehicle set up to
reverse on the brake shifts back to drive on the throttle by itself (see SetGearRequest).
"""

from __future__ import annotations

import time

import pytest

from common.helpers import expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

DYN, KIN = "VEHICLE_DRIVING_MODE_DYNAMICS", "VEHICLE_DRIVING_MODE_KINEMATICS"
EXTERNAL = "VEHICLE_CONTROL_SOURCE_EXTERNAL_AD"

# Reverse is refused above this forward speed (SetGearRequest).
MAX_REVERSE_KPH = 5.0


@pytest.fixture(scope="module")
def dynamics_model(client, vehicle_model):
    """The vehicle model if it has both driving modes, else the first catalog vehicle that has them."""
    objects = client.call("GetObjectCatalog", types=["ENTITY_TYPE_VEHICLE"]).get("objects", [])
    both = [o["name"] for o in objects if {DYN, KIN} <= set(o.get("vehicle", {}).get("driving_modes", []))]
    if not both:
        pytest.skip("no vehicle model with both DYNAMICS and KINEMATICS")
    return vehicle_model if vehicle_model in both else both[0]


@pytest.fixture
def realtime(client):
    """Skips when the time mode waits for StepSimulation: the vehicle would not move by itself."""
    if client.call("GetTimeMode").get("config", {}).get("client_stepping"):
        pytest.skip("time mode uses client stepping; the vehicle needs the simulation to run by itself")


@pytest.fixture
def running(client, play_mode, realtime, make_vehicle, dynamics_model):
    """Temporary vehicles facing east, then START: gear_dyn (DYNAMICS, EXTERNAL_AD), gear_kin (KINEMATICS,
    EXTERNAL_AD), gear_none (DYNAMICS, no control source)."""
    make_vehicle("gear_dyn", model_name=dynamics_model, vehicle_config={"driving_mode": DYN, "control_source": EXTERNAL})
    make_vehicle("gear_kin", dy=10, model_name=dynamics_model, vehicle_config={"driving_mode": KIN, "control_source": EXTERNAL})
    make_vehicle("gear_none", dy=-10, model_name=dynamics_model, vehicle_config={"driving_mode": DYN})
    client.call("ControlScenario", action="SCENARIO_ACTION_START")


def set_gear(client, name, gear):
    return client.call("SetGear", entity_id=name, gear=gear)


def speed_kph(client, name):
    return float(client.call("GetEntityState", entity_id=name).get("speed_mps", 0)) * 3.6


def test_refused_while_stopped(client, play_mode):
    """시나리오가 실행 중이 아니면 SetGear 는 NOT_RUNNING 으로 거절한다."""
    expect_error(lambda: set_gear(client, "gear_dyn", -1), "NOT_RUNNING")


@pytest.mark.parametrize("entity_id, gear, reason", [
    ("", 1, "MISSING_FIELD"),
    ("gear_dyn", -2, "OUT_OF_RANGE"),
    ("gear_dyn", 2, "OUT_OF_RANGE"),
    ("gear_nobody", 1, "ENTITY_NOT_FOUND"),
    ("gear_kin", -1, "WRONG_MODE"),
    ("gear_none", -1, "WRONG_MODE"),
], ids=["no entity_id", "gear -2", "gear 2 (manual, kept for later)", "unknown entity",
        "kinematic vehicle", "no control source"])
def test_refused_while_running(client, running, entity_id, gear, reason):
    """실행 중 SetGear({entity_id}, {gear})는 {reason} 으로 거절한다."""
    expect_error(lambda: set_gear(client, entity_id, gear), reason)


def test_gears_taken_at_stop(client, running):
    """멈춘 EXTERNAL_AD DYNAMICS 차량은 후진·중립·주행을 모두 받는다."""
    for gear in (-1, 0, 1):
        with client.step(f"gear {gear}"):
            set_gear(client, "gear_dyn", gear)


def test_reverse_refused_when_fast(client, running):
    """앞으로 5 km/h 보다 빠르면 후진은 WRONG_MODE 로 거절하고, 멈춘 뒤에는 받는다."""
    with client.step("주행 기어, 가속 0.5"):
        set_gear(client, "gear_dyn", 1)
        client.call("ManualControl", entity_id="gear_dyn", throttle=0.5, brake=0.0, steering=0.0)
        deadline = time.monotonic() + 6.0
        while speed_kph(client, "gear_dyn") <= MAX_REVERSE_KPH * 2 and time.monotonic() < deadline:
            time.sleep(0.2)
        assert speed_kph(client, "gear_dyn") > MAX_REVERSE_KPH * 2

    with client.step("달리는 중 후진"):
        expect_error(lambda: set_gear(client, "gear_dyn", -1), "WRONG_MODE")

    with client.step("제동해 멈춘 뒤 후진"):
        client.call("ManualControl", entity_id="gear_dyn", throttle=0.0, brake=1.0, steering=0.0)
        deadline = time.monotonic() + 6.0
        while speed_kph(client, "gear_dyn") > 1.0 and time.monotonic() < deadline:
            time.sleep(0.2)
        set_gear(client, "gear_dyn", -1)
