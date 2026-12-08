"""Observation API: GetViewpoint, ScreenToWorld, SetViewpoint, CaptureMainView, GetCameraImage (0x01080001-5).

Opens the test suite first. Tests that move the camera put it back where it was (as far as LookAtView
can express it). Image tests are skipped when the simulator renders nothing (headless). Ported from
SimControl tools/observation_check.py (MSVM-3116); rules from the viewpoint messages in simulator.proto
and AutomationApi.md 5.8.
"""

from __future__ import annotations

import base64
import math
from typing import Any, Dict, Tuple

import pytest

from common.helpers import call_or_skip, expect_error, transform

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

NO_RENDERING = "렌더링 없음"


def xyz(v: Dict[str, Any]) -> Tuple[float, float, float]:
    return float(v.get("x", 0.0)), float(v.get("y", 0.0)), float(v.get("z", 0.0))


def angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def off_ray(origin: Dict[str, Any], through: Dict[str, Any], point: Dict[str, Any]) -> float:
    """Distance of point from the ray origin -> through, in metres."""
    o, t, p = xyz(origin), xyz(through), xyz(point)
    d = [t[i] - o[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in d)) or 1.0
    d = [c / n for c in d]
    v = [p[i] - o[i] for i in range(3)]
    along = sum(v[i] * d[i] for i in range(3))
    return math.sqrt(max(sum(c * c for c in v) - along * along, 0.0))


@pytest.fixture
def viewpoint(client, suite) -> Dict[str, Any]:
    """The viewpoint before the test; set back afterwards with look_at at what it looked at."""
    original = client.call("GetViewpoint")
    yield original
    center = original.get("center", {})
    rot = original.get("camera", {}).get("rotation", {})
    pitch_down = -float(rot.get("y", 0.0))  # UE pitch is negative looking down
    if center.get("hit") and float(center.get("distance_m", 0.0)) > 0.0 and 0.0 <= pitch_down <= 90.0:
        client.call("SetViewpoint", look_at={"point": center["location"], "distance_m": center["distance_m"],
                                             "yaw_deg": float(rot.get("z", 0.0)), "pitch_deg": pitch_down})
    else:
        loc = original.get("camera", {}).get("location", {})
        client.call("SetViewpoint", top_down={"x": float(loc.get("x", 0.0)), "y": float(loc.get("y", 0.0))})


@pytest.fixture
def looked_at(viewpoint) -> Dict[str, Any]:
    """The point at the middle of the view; skips when the camera looks at the sky."""
    center = viewpoint.get("center", {})
    if not center.get("hit"):
        pytest.skip("the main camera looks at nothing; point it at the ground")
    return center["location"]


@pytest.fixture(scope="module")
def rendering(client, suite):
    """Skips the image tests when the simulator renders nothing (CaptureMainView UNAVAILABLE)."""
    call_or_skip(lambda: client.call("CaptureMainView", width=64, height=36), NO_RENDERING)


def test_get_viewpoint(client, viewpoint):
    """현재 시점의 화각·창 크기·모드를 읽을 수 있다."""
    assert float(viewpoint.get("horizontal_fov_deg", 0.0)) > 0.0
    assert viewpoint.get("viewport_width", 0) > 0 and viewpoint.get("viewport_height", 0) > 0
    assert viewpoint.get("mode", "VIEWPOINT_MODE_UNSPECIFIED").startswith("VIEWPOINT_MODE_")


def test_screen_to_world_center(client, viewpoint, looked_at):
    """화면 가운데 (0.5, 0.5) 의 ScreenToWorld 결과가 GetViewpoint 의 center 와 같은 지점이다 (0.5 m 이내)."""
    aspect = viewpoint["viewport_width"] / viewpoint["viewport_height"]
    hit = client.call("ScreenToWorld", u=0.5, v=0.5, aspect_ratio=aspect).get("hit", {})
    assert hit.get("hit")
    (ax, ay, _), (bx, by, _) = xyz(hit.get("location", {})), xyz(looked_at)
    assert math.hypot(ax - bx, ay - by) < 0.5


@pytest.mark.parametrize("u, v", [(1.5, 0.5), (0.5, -0.1)], ids=["u 1.5", "v -0.1"])
def test_screen_to_world_out_of_range(client, suite, u, v):
    """화면 밖 좌표 (u {u}, v {v}) 는 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: client.call("ScreenToWorld", u=u, v=v), "OUT_OF_RANGE")


def test_top_down(client, viewpoint, looked_at):
    """top_down 으로 지점을 내려다보면 카메라가 그 지점보다 30 m 넘게 위에 있고 모드는 FREE 다."""
    px, py, pz = xyz(looked_at)
    client.call("SetViewpoint", top_down={"x": px, "y": py})
    after = client.call("GetViewpoint")
    assert float(after.get("camera", {}).get("location", {}).get("z", 0.0)) - pz > 30.0
    assert after.get("mode") == "VIEWPOINT_MODE_FREE"


def test_look_at(client, viewpoint, looked_at):
    """look_at (30 m, yaw 90, pitch 30) 후 카메라 방향이 그 값이고, 지점이 화면 가운데 광선 위에 있다."""
    look = {"point": looked_at, "distance_m": 30.0, "yaw_deg": 90.0, "pitch_deg": 30.0}
    client.call("SetViewpoint", look_at=look)
    after = client.call("GetViewpoint")
    rot = after.get("camera", {}).get("rotation", {})
    assert angle_diff(float(rot.get("z", 0.0)), 90.0) < 2.0
    assert abs(abs(float(rot.get("y", 0.0))) - 30.0) < 2.0
    center = after.get("center", {})
    if center.get("hit"):
        # Something between the camera and the point (a vehicle) may be hit first: check the ray.
        assert off_ray(after["camera"]["location"], center["location"], looked_at) < 0.5


def test_look_at_distance_zero(client, viewpoint):
    """look_at 거리 0 (0 보다 커야 함) 은 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: client.call("SetViewpoint", look_at={"point": {"x": 0, "y": 0, "z": 0}, "distance_m": 0.0}),
                 "OUT_OF_RANGE")


def test_set_viewpoint_empty(client, viewpoint):
    """시점 종류 없이 SetViewpoint 를 요청하면 MISSING_FIELD 로 거절한다."""
    expect_error(lambda: client.call("SetViewpoint"), "MISSING_FIELD")


def test_follow_while_editing(client, viewpoint, edit_mode, make_vehicle):
    """편집 모드에서 차량 따라가기(follow)는 WRONG_MODE 로 거절한다."""
    vehicle = make_vehicle("autotest_obs_edit_car").get("entity_id")
    expect_error(lambda: client.call("SetViewpoint", follow={"entity_id": vehicle}), "WRONG_MODE")


@pytest.fixture
def playing_vehicle(client, viewpoint, play_mode, make_vehicle) -> str:
    """A vehicle created for this run while the scenario plays."""
    client.call("ControlScenario", action="SCENARIO_ACTION_START")
    return make_vehicle("autotest_obs_car").get("entity_id")


def test_follow_while_playing(client, playing_vehicle):
    """재생 중에는 차량을 따라갈 수 있고, GetViewpoint 가 그 차량을 대상으로 보고한다."""
    client.call("SetViewpoint", follow={"entity_id": playing_vehicle, "mode": "VIEWPOINT_MODE_FOCUS"})
    after = client.call("GetViewpoint")
    assert after.get("target_entity_id") == playing_vehicle
    assert after.get("mode") == "VIEWPOINT_MODE_FOCUS"


def test_follow_mode_free(client, playing_vehicle):
    """따라가기 모드로 FREE 를 주면 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: client.call("SetViewpoint", follow={"entity_id": playing_vehicle, "mode": "VIEWPOINT_MODE_FREE"}),
                 "OUT_OF_RANGE")


@pytest.mark.parametrize("fields, magic", [
    ({}, b"\xff\xd8"),
    ({"format": "IMAGE_FORMAT_PNG", "width": 320, "height": 180}, b"\x89PNG"),
], ids=["JPEG", "PNG 320x180"])
def test_capture_main_view(client, rendering, fields, magic):
    """메인 화면을 {fields} 로 캡처하면 그 형식의 이미지와 요청한 크기를 돌려준다."""
    answer = client.call("CaptureMainView", **fields)
    data = base64.b64decode(answer.get("data", ""))  # MessageToDict gives bytes as base64
    assert data[:len(magic)] == magic
    if fields.get("width"):
        assert answer.get("width") == fields["width"] and answer.get("height") == fields["height"]


def test_capture_width_out_of_range(client, rendering):
    """캡처 너비 8 (허용 16~3840) 은 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: client.call("CaptureMainView", width=8), "OUT_OF_RANGE")


def test_camera_image_unknown_entity(client, rendering):
    """없는 엔티티의 카메라 이미지를 요청하면 ENTITY_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("GetCameraImage", entity_id="autotest_obs_nobody"), "ENTITY_NOT_FOUND")


@pytest.fixture(scope="module")
def camera_model(client) -> str:
    """A camera sensor model from GetObjectCatalog; skips when there is none."""
    objects = client.call("GetObjectCatalog", types=["ENTITY_TYPE_SENSOR"]).get("objects", [])
    camera = next((o for o in objects if o.get("sub_category") == "Camera"), None)
    if camera is None:
        pytest.skip("no camera sensor model in GetObjectCatalog")
    return camera["name"]


def test_camera_sensor_image(client, rendering, camera_model, playing_vehicle):
    """재생 중 차량에 단 카메라 센서의 이미지를 받을 수 있다 (JPEG 또는 PNG, 크기와 시뮬레이션 시간 포함)."""
    with client.step("차량에 카메라 센서 장착"):
        sensor = client.call("CreateEntity", entity_id="autotest_obs_camera", entity_type="ENTITY_TYPE_SENSOR",
                             model_name=camera_model, initial_transform=transform(0.0, 0.0, 2.0),
                             sensor_config={"parent_entity_id": playing_vehicle}).get("entity_id")
        # Deleted with its parent (make_vehicle's teardown, or the end of the run).

    with client.step("카메라 이미지 받기"):
        image = call_or_skip(lambda: client.call("GetCameraImage", entity_id=sensor), NO_RENDERING)
        data = base64.b64decode(image.get("data", ""))
        magic = b"\x89PNG" if image.get("format") == "IMAGE_FORMAT_PNG" else b"\xff\xd8"
        assert data[:len(magic)] == magic
        assert image.get("width", 0) > 0 and image.get("height", 0) > 0
        assert image.get("time_stamp") is not None
