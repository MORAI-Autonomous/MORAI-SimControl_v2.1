"""Sweep: every object model in GetObjectCatalog (markers `objects` and `vehicles` / `pedestrians` /
`obstacles` / `sensors`; run with `run_all.py objects` or one of those).

For each model, in the test suite's scenario: create it in the editing mode where the main camera
looks, check where it was put, its listing and its settings, play a few seconds and check it is still
there and did not fall through the ground, then stop, return to editing and delete it. A sensor is
mounted on a test vehicle instead; a camera is also asked for an image while playing.
"""

from __future__ import annotations

import math

import pytest

from common.helpers import play_for, stop_scenario, transform, wait_ready
from morai_client import ApiError

pytestmark = [pytest.mark.sweep, pytest.mark.public, pytest.mark.objects]

PLAY_SECONDS = 2.0
PLACE_TOLERANCE_M = 1.0
FALL_LIMIT_M = 5.0
# A pedestrian's reference point is its pelvis (AutomationApi.md 4.4, 5.4): it is created at that height,
# taken as half the catalog height, or this when the catalog has none.
DEFAULT_PELVIS_M = 0.9


@pytest.fixture(scope="module")
def variable_time(client, suite):
    """Plays in VARIABLE time so the scenario runs on its own; the setting is restored after the sweep."""
    stop_scenario(client)
    original = client.call("GetTimeMode").get("config", {})
    client.call("SetTimeMode", config={"mode": "TIME_MODE_VARIABLE", "target_fps": 30, "physics_delta_time_ms": 10})
    yield
    stop_scenario(client)
    client.call("SetTimeMode", config=original)


@pytest.fixture
def editing(client, suite, variable_time):
    """Editing mode before the test; back to editing (stopped) after it."""
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    wait_ready(client)
    yield
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    wait_ready(client)


def _delete(client, entity_id: str) -> None:
    try:
        client.call("DeleteEntity", entity_id=entity_id)
    except ApiError as e:
        if e.reason_name != "ENTITY_NOT_FOUND":
            raise


def _distance_xy(a, b) -> float:
    return math.hypot(float(a.get("x", 0)) - float(b.get("x", 0)), float(a.get("y", 0)) - float(b.get("y", 0)))


def _sweep_one(client, spot, model: str, entity_id: str, check_settings: bool, lift: float = 0.0) -> None:
    """lift: metres above the ground to create at (a pedestrian's pelvis height)."""
    x, y, z = spot
    z += lift
    want = {"x": x, "y": y, "z": z}
    try:
        with client.step("편집 모드에서 생성"):
            answer = client.call("CreateEntity", entity_id=entity_id, model_name=model,
                                 initial_transform=transform(x, y, z))
            assert answer.get("entity_id") == entity_id
            assert answer.get("model_name") == model

        with client.step("생성 위치·목록·설정 확인"):
            state = client.call("GetEntityState", entity_id=entity_id)
            got = state.get("transform", {}).get("location", {})
            assert _distance_xy(got, want) <= PLACE_TOLERANCE_M, f"placed at {got}, asked {want}"
            listed = {e.get("entity_id"): e for e in client.call("ListEntities").get("entities", [])}
            assert entity_id in listed and listed[entity_id].get("model_name") == model
            if check_settings:
                client.call("GetEntitySettings", entity_id=entity_id)

        with client.step(f"{PLAY_SECONDS:.0f}초 재생 후에도 있고 지면 아래로 빠지지 않음"):
            play_for(client, PLAY_SECONDS)
            wait_ready(client)
            state = client.call("GetEntityState", entity_id=entity_id)
            now_z = float(state.get("transform", {}).get("location", {}).get("z", 0))
            assert now_z > z - FALL_LIMIT_M, f"fell through the ground: z {now_z:.2f} (placed at {z:.2f})"
    finally:
        with client.step("편집 모드로 돌아가 삭제"):
            stop_scenario(client)
            client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
            wait_ready(client)
            _delete(client, entity_id)
            listed = [e.get("entity_id") for e in client.call("ListEntities").get("entities", [])]
            assert entity_id not in listed, "still listed after DeleteEntity"


@pytest.mark.vehicles
def test_vehicle(client, editing, spot, vehicle_item):
    """차량 모델 '{vehicle_item[_id]}' 을 생성·조회·재생·삭제할 수 있다."""
    _sweep_one(client, spot, vehicle_item["name"], "sweep_vehicle", check_settings=True)


def _pelvis(item) -> float:
    height = float(item.get("dimensions", {}).get("height", 0) or 0)
    return height / 2 if height > 0 else DEFAULT_PELVIS_M


@pytest.mark.pedestrians
def test_pedestrian(client, editing, spot, pedestrian_item):
    """보행자 모델 '{pedestrian_item[_id]}' 을 명세대로 지면 + 허리 높이에 생성·조회·재생·삭제할 수 있다."""
    _sweep_one(client, spot, pedestrian_item["name"], "sweep_pedestrian", check_settings=False,
               lift=_pelvis(pedestrian_item))


@pytest.mark.pedestrians
def test_pedestrian_at_ground(client, editing, spot, pedestrian_item):
    """보행자 모델 '{pedestrian_item[_id]}' 을 지면 높이(허리까지 묻힘)로 만들어도 재생 중 바닥을 뚫고 떨어지지 않는다 (MSVM-3127)."""
    # The spec buries a pedestrian created at the ground's z to the waist (5.4); it must still not
    # fall through the ground. The ground's z is passed exactly, as a caller would.
    x, y, z = spot
    _sweep_one(client, (x, y, round(z, 3)), pedestrian_item["name"], "sweep_pedestrian_ground",
               check_settings=False)


@pytest.mark.obstacles
def test_obstacle(client, editing, spot, obstacle_item):
    """장애물 모델 '{obstacle_item[_id]}' 을 생성·조회·재생·삭제할 수 있다."""
    _sweep_one(client, spot, obstacle_item["name"], "sweep_obstacle", check_settings=False)


@pytest.fixture
def rig(client, editing, spot, vehicle_model):
    """A test vehicle to mount sensors on, deleted after the test (in editing mode)."""
    x, y, z = spot
    entity_id = client.call("CreateEntity", entity_id="sweep_rig", model_name=vehicle_model,
                            initial_transform=transform(x, y, z)).get("entity_id", "sweep_rig")
    yield entity_id
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    wait_ready(client)
    _delete(client, entity_id)


@pytest.mark.sensors
def test_sensor(client, rig, sensor_item):
    """센서 모델 '{sensor_item[_id]}' 을 차량에 장착·조회하고, 재생 중 데이터(카메라는 이미지)를 받을 수 있으며 삭제된다."""
    model = sensor_item["name"]
    entity_id = "sweep_sensor"
    is_camera = "camera" in (sensor_item.get("sub_category", "") + model).lower()
    try:
        with client.step("차량에 장착"):
            answer = client.call("CreateEntity", entity_id=entity_id, model_name=model,
                                 sensor_config={"parent_entity_id": rig})
            assert answer.get("entity_id") == entity_id

        with client.step("목록·설정 확인"):
            listed = {e.get("entity_id"): e for e in client.call("ListEntities").get("entities", [])}
            assert listed.get(entity_id, {}).get("parent_id") == rig
            client.call("GetEntitySettings", entity_id=entity_id)

        with client.step(f"{PLAY_SECONDS:.0f}초 재생" + (" 후 카메라 이미지" if is_camera else "")):
            play_for(client, PLAY_SECONDS)
            wait_ready(client)
            client.call("GetEntityState", entity_id=entity_id)
            if is_camera:
                try:
                    image = client.call("GetCameraImage", entity_id=entity_id)
                    assert image, "GetCameraImage answered nothing"
                except ApiError as e:
                    if e.reason_name != "UNAVAILABLE":  # no rendering: not this model's fault
                        raise
                    if e.record is not None:
                        e.record.expected_refusal = True
    finally:
        with client.step("편집 모드로 돌아가 삭제"):
            stop_scenario(client)
            client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
            wait_ready(client)
            _delete(client, entity_id)
