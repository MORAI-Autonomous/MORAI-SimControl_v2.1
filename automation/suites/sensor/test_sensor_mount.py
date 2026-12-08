"""Sensors: mounting with CreateEntity (sensor_config), moving the mount with SetEntityTransform,
and Set/GetEntitySettings with sensor_config, in the editing and the playing mode.

Ported from SimControl tools/sensor_check.py (MSVM-3116); rules from SensorConfig in
entity_control.proto and AutomationApi.md 5.5 / 6.3. Sensor models come from GetObjectCatalog
(sub_category Camera / Lidar) instead of command-line arguments. Edits stay in memory; every
entity made here is deleted again.
"""

from __future__ import annotations

import json

import pytest

from common.helpers import expect_error, stop_scenario, transform
from morai_client import ApiError

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

DYN, KIN = "VEHICLE_DRIVING_MODE_DYNAMICS", "VEHICLE_DRIVING_MODE_KINEMATICS"


@pytest.fixture(scope="module")
def sensors(client):
    """sub_category -> first sensor model of GetObjectCatalog (whole row)."""
    found = {}
    for row in client.call("GetObjectCatalog", types=["ENTITY_TYPE_SENSOR"]).get("objects", []):
        found.setdefault(row.get("sub_category", ""), row)
    if not found:
        pytest.skip("no sensor model in GetObjectCatalog")
    return found


@pytest.fixture(scope="module")
def camera(sensors):
    if "Camera" not in sensors:
        pytest.skip("no camera model in GetObjectCatalog")
    return sensors["Camera"]["name"]


@pytest.fixture(scope="module")
def dynamics_model(client, vehicle_model):
    """The vehicle model if it has both driving modes, else the first catalog vehicle that has them."""
    objects = client.call("GetObjectCatalog", types=["ENTITY_TYPE_VEHICLE"]).get("objects", [])
    both = [o["name"] for o in objects if {DYN, KIN} <= set(o.get("vehicle", {}).get("driving_modes", []))]
    if not both:
        pytest.skip("no vehicle model with both DYNAMICS and KINEMATICS")
    return vehicle_model if vehicle_model in both else both[0]


@pytest.fixture
def entity(client, dynamics_model, spot, edit_mode):
    """Factory: entity("name", model, pose, **config) creates any entity in the current mode. The teardown
    goes back to the editing mode first, so what the scenario holds is really removed."""
    made = []

    def make(entity_id: str, model: str, pose, **config):
        answer = client.call("CreateEntity", entity_id=entity_id, model_name=model, initial_transform=pose, **config)
        made.append(answer.get("entity_id", entity_id))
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


@pytest.fixture
def car(entity, dynamics_model, spot):
    """A DYNAMICS vehicle "ss_car" at spot, made in the editing mode."""
    x, y, z = spot
    entity("ss_car", dynamics_model, transform(x, y, z), vehicle_config={"driving_mode": DYN})
    return "ss_car"


def mount(entity, name, model, parent, pose, settings=None):
    config = {"parent_entity_id": parent}
    if settings:
        config["settings_json"] = json.dumps(settings)
    return entity(name, model, pose, sensor_config=config)


def sensor_of(answer):
    """SensorConfig of a Get/SetEntitySettings answer with settings_json parsed into "settings"."""
    config = dict(answer.get("sensor_config", {}))
    config["settings"] = json.loads(config["settings_json"]) if config.get("settings_json") else {}
    return config


def get(client, name):
    return sensor_of(client.call("GetEntitySettings", entity_id=name))


def set_(client, name, settings):
    return sensor_of(client.call("SetEntitySettings", entity_id=name,
                                 sensor_config={"settings_json": json.dumps(settings)}))


def pose_of(config):
    """(x, y, z, yaw) of mount_transform."""
    t = config.get("mount_transform", {})
    loc, rot = t.get("location", {}), t.get("rotation", {})
    return (float(loc.get("x", 0)), float(loc.get("y", 0)), float(loc.get("z", 0)), float(rot.get("z", 0)))


def test_catalog_defaults(client, sensors, camera):
    """카탈로그의 카메라 모델은 default_settings_json(장착 직후 기본 설정)을 갖고 있다."""
    defaults = sensors["Camera"].get("sensor", {}).get("default_settings_json", "")
    assert defaults, f"{camera} has no default_settings_json; run tools/export_sensor_defaults.py"
    assert json.loads(defaults)


def test_mount_on_vehicle(client, entity, car, camera):
    """DYNAMICS 차량에 카메라를 (1.5, 0, 1.6) 위치, resolutionX 1280 으로 장착하면 부모·장착 위치·설정이 그대로 조회된다."""
    with client.step("장착"):
        answer = mount(entity, "ss_cam", camera, car, transform(1.5, 0.0, 1.6), {"resolutionX": 1280})
        assert json.loads(answer.get("settings_json") or "{}").get("resolutionX") == 1280
    with client.step("조회"):
        cam = get(client, "ss_cam")
        assert cam.get("parent_entity_id") == car
        x, _, z, _ = pose_of(cam)
        assert x == pytest.approx(1.5, abs=0.01)
        assert z == pytest.approx(1.6, abs=0.01)
        row = next(e for e in client.call("ListEntities").get("entities", []) if e.get("entity_id") == "ss_cam")
        assert row.get("parent_id") == car


def test_mount_on_kinematics_vehicle(client, entity, dynamics_model, spot, camera):
    """KINEMATICS 차량에도 카메라를 장착할 수 있다."""
    x, y, z = spot
    entity("ss_kin", dynamics_model, transform(x, y + 10, z), vehicle_config={"driving_mode": KIN})
    mount(entity, "ss_kcam", camera, "ss_kin", transform(1.0, 0.0, 1.5))
    assert get(client, "ss_kcam").get("parent_entity_id") == "ss_kin"


def test_mount_lidar(client, entity, car, sensors):
    """라이다를 차량 (0, 0, 2) 에 장착하면 설정을 조회할 수 있다."""
    if "Lidar" not in sensors:
        pytest.skip("no lidar model in GetObjectCatalog")
    mount(entity, "ss_lidar", sensors["Lidar"]["name"], car, transform(0.0, 0.0, 2.0))
    lidar = get(client, "ss_lidar")
    assert lidar.get("parent_entity_id") == car
    assert lidar["settings"]


@pytest.mark.parametrize("parent, settings, reason", [
    ("__nobody__", None, "ENTITY_NOT_FOUND"),
    ("ss_car", {"noSuchKey": 1}, "MALFORMED_REQUEST"),
], ids=["unknown parent", "unknown key"])
def test_mount_refused(client, entity, car, camera, parent, settings, reason):
    """장착 요청이 잘못되면({parent}, {settings}) {reason} 으로 거절하고, 아무것도 장착하지 않는다."""
    expect_error(lambda: mount(entity, "ss_x", camera, parent, transform(0, 0), settings), reason)
    expect_error(lambda: client.call("GetEntitySettings", entity_id="ss_x"), "ENTITY_NOT_FOUND")


def test_infrastructure_sensor(client, entity, spot, camera):
    """부모 없이 만든 카메라는 월드에 서는 인프라 센서이고, mount_transform 에 월드 위치가 나온다."""
    x, y, z = spot
    with client.step("부모 없이 배치"):
        entity("ss_infra", camera, transform(x, y, z + 5.0), sensor_config={})
    with client.step("조회"):
        cam = get(client, "ss_infra")
        assert not cam.get("parent_entity_id")
        px, py, pz, _ = pose_of(cam)
        assert (px, py, pz) == pytest.approx((x, y, z + 5.0), abs=0.05)


def test_infrastructure_sensor_socket_refused(client, entity, spot, camera):
    """부모 없는 인프라 센서에 socket_name 을 주면 MALFORMED_REQUEST 로 거절한다."""
    x, y, z = spot
    expect_error(lambda: entity("ss_x", camera, transform(x, y, z + 5.0),
                                sensor_config={"socket_name": "roof"}), "MALFORMED_REQUEST")


def test_move_mount(client, entity, car, camera):
    """SetEntityTransform 로 장착 위치를 (1.0, 0.2, 2.0), yaw 10 으로 옮기면 부모 기준 mount_transform 에 그대로 나온다."""
    mount(entity, "ss_cam", camera, car, transform(1.5, 0.0, 1.6))
    client.call("SetEntityTransform", entity_id="ss_cam", transform=transform(1.0, 0.2, 2.0, 10.0))
    x, y, z, yaw = pose_of(get(client, "ss_cam"))
    assert (x, y, z) == pytest.approx((1.0, 0.2, 2.0), abs=0.01)
    assert yaw == pytest.approx(10.0, abs=0.1)


def test_set_settings_merges(client, entity, car, camera):
    """SetEntitySettings 로 resolutionY 720 만 바꾸면 그 값이 적용되고 resolutionX 1280 은 그대로다."""
    mount(entity, "ss_cam", camera, car, transform(1.5, 0.0, 1.6), {"resolutionX": 1280})
    cam = set_(client, "ss_cam", {"resolutionY": 720})
    assert cam["settings"].get("resolutionY") == 720
    assert cam["settings"].get("resolutionX") == 1280


@pytest.mark.parametrize("config", [
    {"sensor_config": {"settings_json": json.dumps({"resolutionX": "big"})}},
    {"sensor_config": {"mount_transform": transform(0, 0, 3)}},
    {"vehicle_config": {"driving_mode": DYN}},
], ids=["wrong type", "mount_transform", "vehicle_config on a sensor"])
def test_set_settings_refused(client, entity, car, camera, config):
    """센서의 SetEntitySettings 에 잘못된 값·장착 위치·차량 설정을 주면 MALFORMED_REQUEST 로 거절한다."""
    mount(entity, "ss_cam", camera, car, transform(1.5, 0.0, 1.6))
    expect_error(lambda: client.call("SetEntitySettings", entity_id="ss_cam", **config), "MALFORMED_REQUEST")


def test_play_changes_dropped_on_stop(client, entity, car, dynamics_model, spot, camera):
    """편집 모드 장착은 PLAY 에서도 유지되고, PLAY 중 장착·설정 변경은 이번 실행에만 적용되어 STOP 하면 사라진다."""
    x, y, z = spot
    with client.step("편집 모드에서 장착"):
        entity("ss_kin", dynamics_model, transform(x, y + 10, z), vehicle_config={"driving_mode": KIN})
        mount(entity, "ss_cam", camera, car, transform(1.5, 0.0, 1.6), {"resolutionX": 1280})
        client.call("SetEntityTransform", entity_id="ss_cam", transform=transform(1.0, 0.2, 2.0, 10.0))
        mount(entity, "ss_kcam", camera, "ss_kin", transform(1.0, 0.0, 1.5))

    with client.step("PLAY 로 전환 후 유지 확인"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        cam = get(client, "ss_cam")
        assert cam["settings"].get("resolutionX") == 1280
        assert pose_of(cam)[2] == pytest.approx(2.0, abs=0.01)
        assert get(client, "ss_kcam").get("parent_entity_id") == "ss_kin"

    with client.step("PLAY 중 임시 장착과 설정 변경"):
        answer = mount(entity, "ss_tmp", camera, "ss_kin", transform(0, 0, 1.0))
        assert not answer.get("persistent", False)
        set_(client, "ss_cam", {"resolutionX": 800})

    with client.step("실행 후 STOP"):
        client.call("ControlScenario", action="SCENARIO_ACTION_START")
        client.call("ControlScenario", action="SCENARIO_ACTION_STOP")

    with client.step("임시 장착과 변경이 사라짐"):
        expect_error(lambda: client.call("GetEntitySettings", entity_id="ss_tmp"), "ENTITY_NOT_FOUND")
        assert get(client, "ss_cam")["settings"].get("resolutionX") == 1280

    with client.step("편집 모드에서도 저장되지 않음"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
        expect_error(lambda: client.call("GetEntitySettings", entity_id="ss_tmp"), "ENTITY_NOT_FOUND")
        assert get(client, "ss_cam")["settings"].get("resolutionX") == 1280


def test_sensor_deleted_with_vehicle(client, entity, car, camera):
    """차량을 지우면 장착된 센서도 함께 지워진다."""
    mount(entity, "ss_cam", camera, car, transform(1.5, 0.0, 1.6))
    client.call("DeleteEntity", entity_id=car)
    expect_error(lambda: client.call("GetEntitySettings", entity_id="ss_cam"), "ENTITY_NOT_FOUND")
