"""Handing driving over while playing: SetEntitySettings with control_source alone, MANUAL <->
EXTERNAL_AD, on a running DYNAMICS vehicle (MSVM-3083).

Ported from SimControl tools/handover_check.py (MSVM-3116); rules from AutomationApi.md 6.2
("Handing driving over while playing") and VehicleControlSource in vehicle.proto. Instead of a saved
EGO, the fixture creates one in the editing mode (role EGO, DYNAMICS, EXTERNAL_AD) and deletes it
afterwards. The spot must be a free, straight road with room to drive east.
"""

from __future__ import annotations

import time

import pytest

from common.helpers import expect_error, stop_scenario, transform
from morai_client import ApiError

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

DYN, KIN = "VEHICLE_DRIVING_MODE_DYNAMICS", "VEHICLE_DRIVING_MODE_KINEMATICS"
EXTERNAL = "VEHICLE_CONTROL_SOURCE_EXTERNAL_AD"
MANUAL = "VEHICLE_CONTROL_SOURCE_MANUAL"


@pytest.fixture(scope="module")
def dynamics_model(client, vehicle_model):
    """The vehicle model if it has the DYNAMICS driving mode, else the first catalog vehicle that has it."""
    objects = client.call("GetObjectCatalog", types=["ENTITY_TYPE_VEHICLE"]).get("objects", [])
    dynamic = [o["name"] for o in objects if DYN in o.get("vehicle", {}).get("driving_modes", [])]
    if not dynamic:
        pytest.skip("no vehicle model with DYNAMICS")
    return vehicle_model if vehicle_model in dynamic else dynamic[0]


@pytest.fixture
def ego(client, edit_mode, dynamics_model, spot):
    """An EGO (DYNAMICS, EXTERNAL_AD) made in the editing mode, then the scenario playing. The teardown
    stops, goes back to the editing mode and deletes it."""
    if client.call("GetTimeMode").get("config", {}).get("client_stepping"):
        pytest.skip("time mode uses client stepping; the vehicle needs the simulation to run by itself")
    x, y, z = spot
    client.call("CreateEntity", entity_id="ho_ego", model_name=dynamics_model, initial_transform=transform(x, y, z),
                vehicle_config={"role": "VEHICLE_ROLE_EGO", "driving_mode": DYN, "control_source": EXTERNAL})
    client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
    client.call("ControlScenario", action="SCENARIO_ACTION_START")
    yield "ho_ego"
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    try:
        client.call("DeleteEntity", entity_id="ho_ego")
    except ApiError as e:
        if e.reason_name != "ENTITY_NOT_FOUND":
            raise


def source_of(client, name):
    return client.call("GetEntitySettings", entity_id=name).get("vehicle_config", {}).get("control_source")


def speed_of(client, name):
    return float(client.call("GetEntityState", entity_id=name).get("speed_mps", 0))


def switch(client, name, source):
    return client.call("SetEntitySettings", entity_id=name, vehicle_config={"control_source": source})


def hold(client, name, seconds_, throttle=0.0, brake=0.0):
    """Sends the same pedals at 10 Hz for seconds_."""
    for _ in range(int(seconds_ * 10)):
        client.call("ManualControl", entity_id=name, throttle=throttle, brake=brake, steering=0.0)
        time.sleep(0.1)


def test_handover_keeps_speed(client, ego):
    """주행 중 EXTERNAL_AD → MANUAL 로 넘기면 속도가 유지되고 ManualControl 은 WRONG_MODE, 다시 EXTERNAL_AD 로 넘기면 첫 명령(제동)부터 따른다."""
    with client.step("네트워크로 3 초 가속"):
        assert source_of(client, ego) == EXTERNAL
        hold(client, ego, 3.0, throttle=0.5)
        before = speed_of(client, ego)
        assert before > 2.0

    with client.step("MANUAL 로 전환"):
        answer = switch(client, ego, MANUAL)
        assert answer.get("vehicle_config", {}).get("control_source") == MANUAL

    with client.step("3 초 동안 속도 유지"):
        time.sleep(3.0)
        after = speed_of(client, ego)
        assert abs(after - before) < max(1.0, before * 0.1)

    with client.step("MANUAL 중 ManualControl 은 거절"):
        expect_error(lambda: client.call("ManualControl", entity_id=ego, throttle=0.5, brake=0.0, steering=0.0),
                     "WRONG_MODE")

    with client.step("EXTERNAL_AD 로 돌려 3 초 제동"):
        switch(client, ego, EXTERNAL)
        held = speed_of(client, ego)
        hold(client, ego, 3.0, brake=1.0)
        assert speed_of(client, ego) < held - 1.0


@pytest.mark.parametrize("config", [
    {"control_source": "VEHICLE_CONTROL_SOURCE_NONE"},
    {"control_source": "VEHICLE_CONTROL_SOURCE_INTERNAL_AI"},
    {"role": "VEHICLE_ROLE_EGO", "control_source": MANUAL},
], ids=["NONE", "INTERNAL_AI", "role with control source"])
def test_refused_while_playing(client, ego, config):
    """실행 중에는 MANUAL ↔ EXTERNAL_AD 전환만 되고, {config} 는 WRONG_MODE 로 거절한다."""
    expect_error(lambda: client.call("SetEntitySettings", entity_id=ego, vehicle_config=config), "WRONG_MODE")


def test_npc_handover(client, ego, make_vehicle, dynamics_model):
    """DYNAMICS 차량이면 NPC 도 실행 중에 EXTERNAL_AD → MANUAL 로 넘길 수 있다."""
    make_vehicle("ho_npc", dy=10, model_name=dynamics_model,
                 vehicle_config={"driving_mode": DYN, "control_source": EXTERNAL})
    assert switch(client, "ho_npc", MANUAL).get("vehicle_config", {}).get("control_source") == MANUAL


def test_stop_restores_saved_source(client, ego):
    """실행 중 MANUAL 로 넘긴 제어 주체는 이번 실행에만 적용되어, STOP 하면 저장된 EXTERNAL_AD 로 돌아온다."""
    with client.step("MANUAL 로 전환"):
        switch(client, ego, MANUAL)
    with client.step("STOP 후 저장된 값 확인"):
        client.call("ControlScenario", action="SCENARIO_ACTION_STOP")
        # The objects are rebuilt after a stop; read the settings once ready (AutomationApi.md 3.6).
        deadline = time.time() + 10.0
        while not client.call("GetScenarioStatus").get("ready") and time.time() < deadline:
            time.sleep(0.2)
        assert source_of(client, ego) == EXTERNAL
