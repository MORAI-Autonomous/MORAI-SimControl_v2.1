"""Vehicle settings: CreateEntity / SetEntitySettings / GetEntitySettings with vehicle_config
(role, driving mode, control source, settings_json, initial speed).

Ported from SimControl tools/vehicle_settings_check.py (MSVM-3116); rules from VehicleConfig in
entity_control.proto, VehicleRole / VehicleControlSource in vehicle.proto and AutomationApi.md 6.2.
Edits stay in memory; every vehicle made here is deleted again.
"""

from __future__ import annotations

import json
import time

import pytest

from common.helpers import expect_error, play_for, stop_scenario, transform
from morai_client import ApiError

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

DYN, KIN = "VEHICLE_DRIVING_MODE_DYNAMICS", "VEHICLE_DRIVING_MODE_KINEMATICS"
EGO, NPC = "VEHICLE_ROLE_EGO", "VEHICLE_ROLE_NPC"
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
def vehicle(client, dynamics_model, spot, edit_mode):
    """Factory: vehicle("name", dy=0, **vehicle_config) creates a vehicle in the current mode. The
    teardown goes back to the editing mode first, so vehicles of the scenario are really removed."""
    made = []

    def make(entity_id: str, dy: float = 0.0, **config):
        x, y, z = spot
        fields = {"vehicle_config": config} if config else {}
        answer = client.call("CreateEntity", entity_id=entity_id, model_name=dynamics_model,
                             initial_transform=transform(x, y + dy, z), **fields)
        made.append(entity_id)
        return answer

    yield make
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    for entity_id in reversed(made):
        try:
            client.call("DeleteEntity", entity_id=entity_id)
        except ApiError as e:
            if e.reason_name != "ENTITY_NOT_FOUND":
                raise


def config_of(answer):
    """VehicleConfig of a Get/SetEntitySettings answer with settings_json parsed into "settings"."""
    config = dict(answer.get("vehicle_config", {}))
    config["settings"] = json.loads(config["settings_json"]) if config.get("settings_json") else {}
    return config


def get(client, name):
    return config_of(client.call("GetEntitySettings", entity_id=name))


def set_(client, name, **config):
    return config_of(client.call("SetEntitySettings", entity_id=name, vehicle_config=config))


def mass(config):
    return config["settings"].get("vehicleSetup", {}).get("mass")


def test_new_vehicle_defaults(client, vehicle):
    """설정 없이 만든 차량은 NPC 이고 제어 주체(control_source)는 NONE 이다."""
    vehicle("vs_a")
    config = get(client, "vs_a")
    assert config.get("role") == NPC
    assert config.get("control_source") == "VEHICLE_CONTROL_SOURCE_NONE"


def test_create_with_dynamics_settings(client, vehicle):
    """DYNAMICS + settings_json(mass 1800)로 만들면 응답과 조회 모두 그 값이 적용된 전체 설정을 돌려준다."""
    answer = vehicle("vs_a", driving_mode=DYN, settings_json=json.dumps({"vehicleSetup": {"mass": 1800}}))
    assert json.loads(answer.get("settings_json") or "{}").get("vehicleSetup", {}).get("mass") == 1800
    config = get(client, "vs_a")
    assert config.get("driving_mode") == DYN
    assert mass(config) == 1800


@pytest.mark.parametrize("config", [
    {"driving_mode": KIN, "settings_json": json.dumps({"vehicleSetup": {"mass": 1}})},
    {"driving_mode": DYN, "settings_json": json.dumps({"vehicleSetup": {"noSuchKey": 1}})},
], ids=["settings_json with KINEMATICS", "unknown key"])
def test_create_refused_settings(client, vehicle, config):
    """CreateEntity 의 잘못된 settings_json({config})은 MALFORMED_REQUEST 로 거절하고, 아무것도 만들지 않는다."""
    expect_error(lambda: vehicle("vs_x", dy=20, **config), "MALFORMED_REQUEST")
    expect_error(lambda: client.call("GetEntitySettings", entity_id="vs_x"), "ENTITY_NOT_FOUND")


def test_set_value_merges(client, vehicle):
    """SetEntitySettings 로 axle1.trackWidth 만 바꾸면 그 값이 적용되고 나머지 값(mass)은 그대로다."""
    vehicle("vs_a", driving_mode=DYN, settings_json=json.dumps({"vehicleSetup": {"mass": 1800}}))
    track = get(client, "vs_a")["settings"].get("axle1", {}).get("trackWidth", 0) + 10
    config = set_(client, "vs_a", settings_json=json.dumps({"axle1": {"trackWidth": track}}))
    assert config["settings"].get("axle1", {}).get("trackWidth") == pytest.approx(track, abs=0.01)
    assert mass(config) == 1800


@pytest.mark.parametrize("settings_json", [
    json.dumps({"axle3": {"mass": 1}}),
    json.dumps({"vehicleSetup": {"mass": "heavy"}}),
    "mass=1",
], ids=["unknown key", "wrong type", "not JSON"])
def test_set_refused_settings(client, vehicle, settings_json):
    """SetEntitySettings 의 잘못된 settings_json {settings_json} 은 MALFORMED_REQUEST 로 거절한다."""
    vehicle("vs_a", driving_mode=DYN)
    expect_error(lambda: set_(client, "vs_a", settings_json=settings_json), "MALFORMED_REQUEST")


def test_set_settings_json_on_kinematics_refused(client, vehicle):
    """KINEMATICS 차량에 settings_json 을 주면 MALFORMED_REQUEST 로 거절한다."""
    vehicle("vs_a", driving_mode=KIN)
    expect_error(lambda: set_(client, "vs_a", settings_json=json.dumps({"vehicleSetup": {"mass": 1}})),
                 "MALFORMED_REQUEST")


def test_set_unknown_entity(client, edit_mode):
    """없는 엔티티의 SetEntitySettings 는 ENTITY_NOT_FOUND 로 거절한다."""
    expect_error(lambda: set_(client, "__nobody__", driving_mode=DYN), "ENTITY_NOT_FOUND")


def test_role_ego_sets_defaults(client, vehicle):
    """역할을 EGO 로 바꾸면 주행 모드가 DYNAMICS, 제어 주체가 EXTERNAL_AD 로 함께 바뀐다."""
    vehicle("vs_a", driving_mode=KIN)
    config = set_(client, "vs_a", role=EGO)
    assert config.get("role") == EGO
    assert config.get("driving_mode") == DYN
    assert config.get("control_source") == "VEHICLE_CONTROL_SOURCE_EXTERNAL_AD"


def test_role_npc_sets_defaults(client, vehicle):
    """역할을 NPC 로 바꾸면 주행 모드가 KINEMATICS, 제어 주체가 INTERNAL_AI 로 함께 바뀐다."""
    vehicle("vs_a", role=EGO)
    config = set_(client, "vs_a", role=NPC)
    assert config.get("role") == NPC
    assert config.get("driving_mode") == KIN
    assert config.get("control_source") == "VEHICLE_CONTROL_SOURCE_INTERNAL_AI"


def test_fields_in_same_request_win(client, vehicle):
    """역할과 함께 준 주행 모드·settings_json 은 역할 기본값 뒤에 적용되어 이긴다 (NPC + DYNAMICS + mass 1500)."""
    vehicle("vs_a", driving_mode=KIN)
    config = set_(client, "vs_a", role=NPC, driving_mode=DYN,
                  settings_json=json.dumps({"vehicleSetup": {"mass": 1500}}))
    assert config.get("driving_mode") == DYN
    assert mass(config) == 1500


def test_second_ego_demotes_first(client, vehicle):
    """EGO 한도(기본 1대)를 넘겨 EGO 를 하나 더 만들면 먼저 있던 EGO 가 NPC 로 바뀐다."""
    vehicle("vs_a")
    vehicle("vs_b", dy=10)
    with client.step("vs_a 를 EGO 로"):
        set_(client, "vs_a", role=EGO)
    with client.step("vs_b 도 EGO 로"):
        assert set_(client, "vs_b", role=EGO).get("role") == EGO
    with client.step("vs_a 는 NPC 가 됨"):
        assert get(client, "vs_a").get("role") == NPC


def test_settings_kept_across_play(client, vehicle):
    """편집 모드에서 바꾼 설정은 PLAY 로 전환했다 다시 편집 모드로 돌아와도 유지되고, PLAY 중 차량 설정 변경은 WRONG_MODE 로 거절한다."""
    with client.step("편집 모드에서 설정"):
        vehicle("vs_a", driving_mode=DYN, settings_json=json.dumps({"vehicleSetup": {"mass": 1800}}))
        vehicle("vs_b", dy=10)
        set_(client, "vs_b", role=EGO, driving_mode=DYN, settings_json=json.dumps({"vehicleSetup": {"mass": 1500}}))

    with client.step("PLAY 로 전환 후 유지 확인"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        assert mass(get(client, "vs_a")) == 1800
        b = get(client, "vs_b")
        assert mass(b) == 1500
        assert b.get("role") == EGO

    with client.step("PLAY 중 설정 변경은 거절"):
        expect_error(lambda: set_(client, "vs_a", driving_mode=DYN), "WRONG_MODE")

    with client.step("편집 모드로 돌아와 유지 확인"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
        assert mass(get(client, "vs_a")) == 1800
        assert mass(get(client, "vs_b")) == 1500


def test_create_with_role_refused_in_play(client, play_mode, make_vehicle):
    """PLAY 에서 역할(role)을 주고 CreateEntity 하면 WRONG_MODE 로 거절한다."""
    expect_error(lambda: make_vehicle("vs_p", dy=20, vehicle_config={"role": NPC}), "WRONG_MODE")


def test_create_with_settings_in_play(client, play_mode, make_vehicle, dynamics_model):
    """PLAY 에서도 주행 모드와 settings_json(mass 1200)을 주고 임시 차량을 만들 수 있다."""
    answer = make_vehicle("vs_p", dy=20, model_name=dynamics_model, vehicle_config={
        "driving_mode": DYN, "settings_json": json.dumps({"vehicleSetup": {"mass": 1200}})})
    assert json.loads(answer.get("settings_json") or "{}").get("vehicleSetup", {}).get("mass") == 1200
    assert not answer.get("persistent", False)


def speed_of(client, name):
    return float(client.call("GetEntityState", entity_id=name).get("speed_mps", 0))


def test_initial_speed_set_and_read(client, vehicle):
    """편집 모드에서 CreateEntity 로 준 초기 속도(10 m/s)를 GetEntitySettings 로 읽고, SetEntitySettings 로 바꾼다(MSVM-3139)."""
    answer = vehicle("vs_a", initial_speed_mps=10.0)
    assert answer.get("persistent")
    assert get(client, "vs_a").get("initial_speed_mps") == pytest.approx(10.0, abs=0.01)
    assert set_(client, "vs_a", initial_speed_mps=4.5).get("initial_speed_mps") == pytest.approx(4.5, abs=0.01)
    with client.step("다른 필드만 바꾸면 초기 속도는 그대로"):
        assert set_(client, "vs_a", driving_mode=DYN).get("initial_speed_mps") == pytest.approx(4.5, abs=0.01)
    with client.step("0 으로 되돌림"):
        assert set_(client, "vs_a", initial_speed_mps=0.0).get("initial_speed_mps", 0.0) == pytest.approx(0.0, abs=0.01)


@pytest.mark.parametrize("speed", [-1.0, 100.5], ids=["negative", "over 100"])
def test_initial_speed_out_of_range(client, vehicle, speed):
    """범위(0-100 m/s)를 벗어난 초기 속도 {speed} 는 CreateEntity·SetEntitySettings 모두 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: vehicle("vs_x", dy=20, initial_speed_mps=speed), "OUT_OF_RANGE")
    expect_error(lambda: client.call("GetEntitySettings", entity_id="vs_x"), "ENTITY_NOT_FOUND")
    vehicle("vs_a")
    expect_error(lambda: set_(client, "vs_a", initial_speed_mps=speed), "OUT_OF_RANGE")


def test_initial_speed_starts_play(client, vehicle):
    """편집 모드에서 초기 속도 10 m/s 를 준 차량(제어 주체 NONE)은 플레이 시작 직후 움직이고, PLAY 중 변경은 WRONG_MODE 로 거절한다."""
    vehicle("vs_a", driving_mode=DYN, control_source=NONE, initial_speed_mps=10.0)

    with client.step("PLAY 로 전환하면 응답에서 초기 속도가 빠지고, 바꾸려 하면 거절"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        assert "initial_speed_mps" not in get(client, "vs_a")
        expect_error(lambda: set_(client, "vs_a", initial_speed_mps=3.0), "WRONG_MODE")

    with client.step("시작 직후 속도"):
        play_for(client, 0.5)
        assert speed_of(client, "vs_a") > 5.0

    with client.step("편집 모드로 돌아오면 저장된 초기 속도"):
        stop_scenario(client)
        client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
        assert get(client, "vs_a").get("initial_speed_mps") == pytest.approx(10.0, abs=0.01)


def test_create_with_initial_speed_while_running(client, vehicle):
    """실행 중에 CreateEntity 로 초기 속도 8 m/s 를 주고 만든 임시 차량은 그 속도로 출발한다."""
    play_for(client, 0.5)
    answer = vehicle("vs_p", dy=20, driving_mode=DYN, control_source=NONE, initial_speed_mps=8.0)
    assert not answer.get("persistent", False)
    time.sleep(0.3)
    assert speed_of(client, "vs_p") > 4.0
