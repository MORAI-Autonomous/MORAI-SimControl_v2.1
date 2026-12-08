"""Driving by hand: ManualControl (0x01040009) and the control source it needs.

Ported from SimControl tools/manual_control_check.py (MSVM-3116); rules from ManualControlRequest in
entity_control.proto, VehicleControlSource in vehicle.proto and AutomationApi.md 5.7 / 6.2.
The vehicles are made while playing, so they are temporary and gone after the stop. The drive test
needs a free, straight, flat road at the spot with about 30 m of room east.
"""

from __future__ import annotations

import time

import pytest

from common.helpers import expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

DYN, KIN = "VEHICLE_DRIVING_MODE_DYNAMICS", "VEHICLE_DRIVING_MODE_KINEMATICS"
EXTERNAL = "VEHICLE_CONTROL_SOURCE_EXTERNAL_AD"
MANUAL = "VEHICLE_CONTROL_SOURCE_MANUAL"
NONE = "VEHICLE_CONTROL_SOURCE_NONE"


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
        pytest.skip("time mode uses client stepping; ManualControl needs the simulation to run by itself")


@pytest.fixture
def running(client, play_mode, realtime, make_vehicle, dynamics_model):
    """Temporary vehicles facing east, then START: mc_dyn (DYNAMICS, EXTERNAL_AD), mc_kin (KINEMATICS,
    EXTERNAL_AD), mc_none (DYNAMICS, no control source)."""
    make_vehicle("mc_dyn", model_name=dynamics_model, vehicle_config={"driving_mode": DYN, "control_source": EXTERNAL})
    make_vehicle("mc_kin", dy=10, model_name=dynamics_model, vehicle_config={"driving_mode": KIN, "control_source": EXTERNAL})
    make_vehicle("mc_none", dy=-10, model_name=dynamics_model, vehicle_config={"driving_mode": DYN})
    client.call("ControlScenario", action="SCENARIO_ACTION_START")


def drive(client, name, throttle=0.0, brake=0.0, steering=0.0):
    return client.call("ManualControl", entity_id=name, throttle=throttle, brake=brake, steering=steering)


def state(client, name):
    s = client.call("GetEntityState", entity_id=name)
    return {"yaw": float(s.get("transform", {}).get("rotation", {}).get("z", 0)),
            "speed": float(s.get("speed_mps", 0))}


def source_of(client, name):
    return client.call("GetEntitySettings", entity_id=name).get("vehicle_config", {}).get("control_source")


def test_refused_while_stopped(client, play_mode):
    """시나리오가 실행 중이 아니면 ManualControl 은 NOT_RUNNING 으로 거절한다."""
    expect_error(lambda: drive(client, "mc_dyn", throttle=0.5), "NOT_RUNNING")


def test_manual_needs_dynamics(client, play_mode, make_vehicle, dynamics_model):
    """KINEMATICS 차량에 제어 주체 MANUAL 을 주고 만들면 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: make_vehicle("mc_manual", dy=-20, model_name=dynamics_model, vehicle_config={
        "driving_mode": KIN, "control_source": MANUAL}), "OUT_OF_RANGE")


def test_manual_allowed_for_npc(client, play_mode, make_vehicle, dynamics_model):
    """DYNAMICS 차량이면 NPC 에도 제어 주체 MANUAL 을 줄 수 있다."""
    make_vehicle("mc_manual", dy=-20, model_name=dynamics_model, vehicle_config={
        "driving_mode": DYN, "control_source": MANUAL})
    assert source_of(client, "mc_manual") == MANUAL


def test_control_source_as_created(client, running):
    """만들 때 준 제어 주체는 EXTERNAL_AD, 주지 않으면 NONE 으로 조회된다."""
    assert source_of(client, "mc_dyn") == EXTERNAL
    assert source_of(client, "mc_none") == NONE


def test_control_source_change_refused_in_play(client, running):
    """실행 중 NONE → EXTERNAL_AD 로 제어 주체를 바꾸면 WRONG_MODE 로 거절한다 (실행 중에는 MANUAL ↔ EXTERNAL_AD 만 가능)."""
    expect_error(lambda: client.call("SetEntitySettings", entity_id="mc_none",
                                     vehicle_config={"control_source": EXTERNAL}), "WRONG_MODE")


@pytest.mark.parametrize("entity_id, inputs, reason", [
    ("", {"throttle": 0.5}, "MISSING_FIELD"),
    ("mc_dyn", {"throttle": 1.5}, "OUT_OF_RANGE"),
    ("mc_dyn", {"brake": -0.1}, "OUT_OF_RANGE"),
    ("mc_dyn", {"steering": -2.0}, "OUT_OF_RANGE"),
    ("mc_nobody", {"throttle": 0.5}, "ENTITY_NOT_FOUND"),
    ("mc_kin", {"throttle": 0.5}, "WRONG_MODE"),
    ("mc_none", {"throttle": 0.5}, "WRONG_MODE"),
], ids=["no entity_id", "throttle 1.5", "brake -0.1", "steering -2", "unknown entity",
        "kinematic vehicle", "no control source"])
def test_refused_while_running(client, running, entity_id, inputs, reason):
    """실행 중 ManualControl({entity_id}, {inputs})은 {reason} 으로 거절한다."""
    expect_error(lambda: drive(client, entity_id, **inputs), reason)


def test_drive(client, running):
    """EXTERNAL_AD DYNAMICS 차량을 ManualControl 로 가속하면 움직이고, 왼쪽으로 조향하면 yaw 가 커지고, 제동하면 멈춘다."""
    with client.step("가속 0.5, 3 초"):
        drive(client, "mc_dyn", throttle=0.5)
        time.sleep(3.0)
        moving = state(client, "mc_dyn")
        assert moving["speed"] > 1.0

    with client.step("가속 0.3 + 왼쪽 조향 0.5, 1.5 초"):
        drive(client, "mc_dyn", throttle=0.3, steering=0.5)
        time.sleep(1.5)
        turned = state(client, "mc_dyn")
        assert turned["yaw"] - moving["yaw"] > 3.0

    with client.step("제동 1, 3 초"):
        drive(client, "mc_dyn", brake=1.0)
        time.sleep(3.0)
        assert state(client, "mc_dyn")["speed"] < 0.5
