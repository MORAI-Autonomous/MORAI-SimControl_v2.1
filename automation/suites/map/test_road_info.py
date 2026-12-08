"""Road data API: GetRoadsNearby, GetLinkConnections (0x01090001-2).

Reads the lanes and junctions around the spot fixture and checks their connections agree with each
other. The whole module is skipped when the open map has no road data (MGeo). Ported from SimControl
tools/road_info_check.py (MSVM-3116); rules from GetRoadsNearbyRequest / MapLane in simulator.proto
and AutomationApi.md 5.9.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from common.helpers import call_or_skip, expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

RADIUS = 50.0


@pytest.fixture(scope="module")
def at(spot) -> Dict[str, float]:
    x, y, z = spot
    return {"x": x, "y": y, "z": z}


@pytest.fixture(scope="module")
def roads(client, suite, at) -> Dict[str, Any]:
    """GetRoadsNearby around the spot, once; skips the module without road data or without lanes there."""
    answer = call_or_skip(lambda: client.call("GetRoadsNearby", location=at, radius_m=RADIUS), "도로 데이터(MGeo) 없음")
    if not answer.get("lanes"):
        pytest.skip(f"no lane within {RADIUS:g} m of the spot; pass --spot x,y on a road")
    return answer


def lane_of(client, link_id: str, **fields) -> Dict[str, Any]:
    return client.call("GetLinkConnections", link_id=link_id, **fields).get("lane", {})


def test_lanes_nearest_first(roads):
    """주변 차선은 가까운 순서로 정렬되어 있다."""
    dists = [lane.get("distance_m", 0.0) for lane in roads["lanes"]]
    assert dists == sorted(dists)


def test_lanes_within_radius(roads):
    """돌려받은 차선은 모두 요청 반경 안에 있다."""
    farthest = max(lane.get("distance_m", 0.0) for lane in roads["lanes"])
    assert farthest <= RADIUS + 0.01


def test_lane_shape(roads):
    """모든 차선의 중심선은 2 점 이상이고 차선 번호는 1 부터 시작한다."""
    for lane in roads["lanes"]:
        assert len(lane.get("center_line", [])) >= 2, lane.get("link_id")
        assert lane.get("lane_number", 0) >= 1, lane.get("link_id")


def test_max_lanes_truncates(client, roads, at):
    """max_lanes 1 을 주면 차선 하나만 돌려주고 truncated 가 켜진다."""
    if len(roads["lanes"]) < 2:
        pytest.skip("only one lane here")
    one = client.call("GetRoadsNearby", location=at, radius_m=RADIUS, max_lanes=1)
    assert len(one.get("lanes", [])) == 1
    assert one.get("truncated") is True


def test_link_connections_match(client, roads):
    """GetLinkConnections 로 읽은 차선은 GetRoadsNearby 의 같은 차선과 도로·앞뒤 연결이 같다."""
    first = roads["lanes"][0]
    lane = lane_of(client, first["link_id"])
    assert lane.get("link_id") == first["link_id"]
    assert lane.get("road_id") == first.get("road_id")
    assert sorted(lane.get("successor_ids", [])) == sorted(first.get("successor_ids", []))
    assert sorted(lane.get("predecessor_ids", [])) == sorted(first.get("predecessor_ids", []))


def test_finer_tolerance_keeps_points(client, roads):
    """단순화 허용 오차를 줄이면(0.01 m) 중심선 점 수가 같거나 늘어난다."""
    link_id = roads["lanes"][0]["link_id"]
    coarse = len(lane_of(client, link_id).get("center_line", []))
    fine = len(lane_of(client, link_id, simplify_tolerance_m=0.01).get("center_line", []))
    assert fine >= coarse


def test_successors_name_it_back(client, roads):
    """차선의 다음 차선(successor)은 그 차선을 이전 차선(predecessor)으로 가리킨다."""
    checked = 0
    for lane in roads["lanes"][:10]:
        for succ_id in lane.get("successor_ids", [])[:2]:
            with client.step(f"{lane['link_id']} 의 다음 차선 {succ_id}"):
                assert lane["link_id"] in lane_of(client, succ_id).get("predecessor_ids", [])
            checked += 1
        if checked >= 4:
            break
    if not checked:
        pytest.skip("no lane here has a successor")


def test_left_lane_number(client, roads):
    """같은 도로의 왼쪽 차선(차로 변경)은 차선 번호가 하나 작다 (중앙선 쪽)."""
    lane = next((x for x in roads["lanes"] if x.get("left_link_id")), None)
    if lane is None:
        pytest.skip("no lane here has a lane change to the left")
    left = lane_of(client, lane["left_link_id"])
    if left.get("road_id") != lane.get("road_id"):
        pytest.skip("the left lane belongs to another road")
    assert left.get("lane_number") == lane.get("lane_number", 0) - 1


def test_junction_entries_lead_in(client, roads):
    """교차로의 진입 차선은 다음 차선을 통해 그 교차로 안으로 이어진다."""
    junctions = roads.get("junctions", [])
    if not junctions:
        pytest.skip("no junction near the spot (or the map has no junction data)")
    for j in junctions[:2]:
        with client.step(f"교차로 {j['junction_id']}"):
            entries = j.get("entry_link_ids", [])
            assert entries and j.get("exit_link_ids"), "a junction without entries or exits"
            entry = lane_of(client, entries[0])
            inside = [lane_of(client, s).get("junction_id", "") for s in entry.get("successor_ids", [])]
            assert j["junction_id"] in inside, inside


@pytest.mark.parametrize("fields", [
    {"radius_m": 301.0},
    {"max_lanes": 201},
    {"simplify_tolerance_m": -1.0},
], ids=["radius_m 301", "max_lanes 201", "simplify_tolerance_m -1"])
def test_roads_nearby_out_of_range(client, roads, at, fields):
    """범위를 벗어난 값 {fields} 은 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: client.call("GetRoadsNearby", location=at, **fields), "OUT_OF_RANGE")


def test_unknown_link(client, roads):
    """없는 차선 id 는 LINK_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("GetLinkConnections", link_id="autotest_no_such_link"), "LINK_NOT_FOUND")


def test_empty_link(client, roads):
    """차선 id 없이 요청하면 MISSING_FIELD 로 거절한다."""
    expect_error(lambda: client.call("GetLinkConnections"), "MISSING_FIELD")
