"""FindPlacement (0x01090003) in every mode: near a point, in view, latitude / longitude, random,
near a junction and relative to a vehicle. Each place must lie on the lane it names, facing its way.

The whole module is skipped when the open map has no road data (MGeo). Nothing is placed except the
vehicle of the relative tests, which is deleted again. Ported from SimControl tools/placement_check.py
(MSVM-3116); rules from FindPlacementRequest in simulator.proto and AutomationApi.md 5.10.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Tuple

import pytest

from common.helpers import call_or_skip, expect_error
from morai_client import ApiError

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


@pytest.fixture(scope="module")
def at(client, suite, spot) -> Dict[str, float]:
    """The spot; skips the module when the map has no road data or no lane near the spot."""
    x, y, z = spot
    point = {"x": x, "y": y, "z": z}
    roads = call_or_skip(lambda: client.call("GetRoadsNearby", location=point), "도로 데이터(MGeo) 없음")
    if not roads.get("lanes"):
        pytest.skip("no lane near the spot; pass --spot x,y on a road")
    return point


def find(client, **mode) -> Dict[str, Any]:
    return client.call("FindPlacement", **mode)


def xy(v: Dict[str, Any]) -> Tuple[float, float]:
    return float(v.get("x", 0.0)), float(v.get("y", 0.0))


def dist(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def assert_on_lane(client, place: Dict[str, Any]) -> None:
    """The pose lies on its lane's center line (within 5 cm) and faces the lane's way (within 1 degree)."""
    lane = client.call("GetLinkConnections", link_id=place["link_id"], simplify_tolerance_m=0.01)["lane"]
    pts = [xy(q) for q in lane["center_line"]]
    here = xy(place["pose"]["location"])
    best_d, best_yaw = float("inf"), 0.0
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((here[0] - ax) * dx + (here[1] - ay) * dy) / l2))
        d = math.hypot(ax + dx * t - here[0], ay + dy * t - here[1])
        if d < best_d:
            best_d, best_yaw = d, math.degrees(math.atan2(dy, dx))
    yaw = float(place["pose"].get("rotation", {}).get("z", 0.0))
    turn = abs((yaw - best_yaw + 180.0) % 360.0 - 180.0)
    assert best_d < 0.05, f"{best_d:.3f} m off the center line of {place['link_id']}"
    assert turn < 1.0, f"{turn:.2f} deg off the lane's heading"


def test_near_point(client, at):
    """near_point 로 찾은 자리는 그 차선 중심선 위에서 차선 방향을 향한다."""
    assert_on_lane(client, find(client, near_point={"point": {"location": at}}))


def test_in_view_point_by_default(client, at):
    """in_view 는 기본(POINT)으로 화면 가운데 지점을 그대로 주고, 차선 필드는 없다 (MSVM-3051)."""
    hit = client.call("GetViewpoint").get("center", {})
    if not hit.get("hit"):
        pytest.skip("the main camera looks at nothing")
    view = find(client, in_view={})
    assert not view.get("link_id")
    assert dist(xy(view["pose"]["location"]), xy(hit["location"])) < 0.5


def test_in_view_lane_matches_near_point(client, at):
    """in_view 를 LANE 으로 주면 화면 가운데 지점의 near_point 와 같은 차선을 준다."""
    hit = client.call("GetViewpoint").get("center", {})
    if not hit.get("hit"):
        pytest.skip("the main camera looks at nothing")
    near = find(client, near_point={"point": {"location": hit["location"]}})
    view = call_or_skip_placement(lambda: find(client, in_view={"target": "PLACEMENT_TARGET_LANE"}))
    assert view.get("link_id") == near.get("link_id")


def test_in_view_lane_number_needs_lane_target(client, at):
    """in_view 의 lane_number 는 LANE 에서만 쓸 수 있어, POINT(기본) 와 함께 주면 MALFORMED_REQUEST 로 거절한다."""
    expect_error(lambda: find(client, in_view={"lane_number": 1}), "MALFORMED_REQUEST")


def test_in_view_lane_1(client, at):
    """in_view 를 LANE·차선 번호 1 로 주면 교차로 밖의 1 차선 위 자리를 준다."""
    place = call_or_skip_placement(
        lambda: find(client, in_view={"target": "PLACEMENT_TARGET_LANE", "lane_number": 1}))
    assert place.get("lane_number") == 1
    assert not place.get("junction_id")
    assert_on_lane(client, place)


def call_or_skip_placement(call):
    """Some views have no 1st lane near them: skip on PLACEMENT_NOT_FOUND rather than fail."""
    try:
        return call()
    except ApiError as e:
        if e.reason_name == "PLACEMENT_NOT_FOUND":
            pytest.skip(f"no such lane near the view: {e.message}")
        raise


def test_latitude_longitude(client, at):
    """맵 원점의 위경도로 찾은 자리와 맵 좌표 (0, 0) 으로 찾은 자리가 같다 (1 m 이내)."""
    geo = client.call("GetSimulatorSummary").get("map_origin", {}).get("geographic") or {}
    if geo.get("latitude") is None:
        pytest.skip("the map origin has no latitude / longitude")
    with client.step("위경도로 찾기"):
        by_geo = call_or_skip(lambda: find(client, near_point={"point": {"geographic": {
            "latitude": geo["latitude"], "longitude": geo["longitude"]}}}), "맵에 지리 참조 없음")
    with client.step("맵 좌표 (0, 0) 으로 찾기"):
        by_xy = find(client, near_point={"point": {"location": {"x": 0, "y": 0, "z": 0}}})
    apart = dist(xy(by_geo["pose"]["location"]), xy(by_xy["pose"]["location"]))
    assert apart < 1.0, f"{apart:.2f} m apart"


def test_random_same_seed(client, at):
    """random 은 같은 seed 면 같은 자리를 주고, 교차로 밖 차선 위, 화면 가운데에서 100 m 이내다."""
    first = find(client, random={"seed": 7})
    again = find(client, random={"seed": 7})
    assert first["pose"] == again["pose"]
    assert not first.get("junction_id")
    assert_on_lane(client, first)
    hit = client.call("GetViewpoint").get("center", {})
    if hit.get("hit"):
        assert dist(xy(first["pose"]["location"]), xy(hit["location"])) <= 100.0


def test_near_junction(client, at):
    """near_junction 은 가장 가까운 교차로 가운데(5 m 이내)의 그 교차로 차선 위 자리를 준다."""
    place = call_or_skip_placement(lambda: find(client, near_junction={"point": {"location": at}}))
    junction = place.get("junction", {})
    assert junction.get("junction_id")
    assert place.get("junction_id") == junction["junction_id"]
    assert dist(xy(place["pose"]["location"]), xy(junction.get("center", {}))) < 5.0
    assert_on_lane(client, place)


@pytest.fixture
def car_on_road(client, at, edit_mode, spot, make_vehicle) -> Dict[str, Any]:
    """A vehicle on the lane nearest the spot, facing the lane's way: (entity_id, its placement)."""
    place = find(client, near_point={"point": {"location": at}})
    loc, x, y = place["pose"]["location"], spot[0], spot[1]
    answer = make_vehicle("autotest_place_car", dx=float(loc.get("x", 0)) - x, dy=float(loc.get("y", 0)) - y,
                          yaw=float(place["pose"].get("rotation", {}).get("z", 0.0)))
    return {"entity_id": answer.get("entity_id"), "place": place}


def test_relative_own_lane(client, car_on_road):
    """relative (ahead 0) 는 차량이 있는 차선 위 자리를 준다."""
    own = find(client, relative={"entity_id": car_on_road["entity_id"]})
    assert own.get("link_id") == car_on_road["place"].get("link_id")
    assert_on_lane(client, own)


@pytest.mark.parametrize("ahead", [10, -10], ids=["ahead 10", "behind 10"])
def test_relative_ahead(client, car_on_road, ahead):
    """relative ahead_m {ahead} 는 차선을 따라 약 10 m 떨어진 차선 위 자리이고, 차량 자신은 가장 가까운 엔티티로 치지 않는다."""
    here = client.call("GetEntityState", entity_id=car_on_road["entity_id"])["transform"]["location"]
    place = find(client, relative={"entity_id": car_on_road["entity_id"], "ahead_m": ahead})
    assert_on_lane(client, place)
    d = dist(xy(here), xy(place["pose"]["location"]))
    assert 7.0 < d < 10.5, f"{d:.1f} m (a bend shortens the straight line)"
    assert place.get("nearest_entity_id") != car_on_road["entity_id"]


@pytest.mark.parametrize("side", [-1, 1], ids=["left", "right"])
def test_relative_beside(client, car_on_road, side):
    """relative lane_offset {side} 는 차선 번호가 하나 다른 옆 차선을 주고, 옆 차선이 없으면 PLACEMENT_NOT_FOUND 로 거절한다."""
    own = car_on_road["place"]
    request = {"entity_id": car_on_road["entity_id"], "lane_offset": side}
    if side < 0 and own.get("lane_number") == 1:
        # The 1st lane has the center line on its left.
        expect_error(lambda: find(client, relative=request), "PLACEMENT_NOT_FOUND")
        return
    beside = call_or_skip_placement(lambda: find(client, relative=request))
    assert_on_lane(client, beside)
    if beside.get("road_id") == own.get("road_id"):
        assert beside.get("lane_number") == own.get("lane_number", 0) + side


@pytest.mark.parametrize("mode, reason", [
    ({}, "MISSING_FIELD"),
    ({"near_point": {}}, "MISSING_FIELD"),
    ({"random": {"radius_m": 301}}, "OUT_OF_RANGE"),
    ({"relative": {"entity_id": "autotest_place_nobody", "lane_offset": 4}}, "OUT_OF_RANGE"),
    ({"relative": {"entity_id": "autotest_place_nobody"}}, "ENTITY_NOT_FOUND"),
], ids=["no mode", "near_point without a point", "random radius 301", "lane_offset 4", "unknown entity"])
def test_refused(client, at, mode, reason):
    """잘못된 요청 {mode} 은 {reason} 으로 거절한다."""
    expect_error(lambda: find(client, **mode), reason)


def test_lane_99(client, at):
    """없는 차선 번호(99)를 요청하면 PLACEMENT_NOT_FOUND 로 거절한다."""
    expect_error(lambda: find(client, near_point={"point": {"location": at}, "lane_number": 99}), "PLACEMENT_NOT_FOUND")
