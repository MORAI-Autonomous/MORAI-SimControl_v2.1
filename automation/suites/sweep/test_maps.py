"""Sweep: every map in GetMapCatalog (marker `maps`; run with `run_all.py maps`).

For each map: open it, wait until ready, read the summary, look for road data around the camera,
capture the main view, and when the map has roads place a vehicle on a lane, play a few seconds and
check it stayed on the map. Each map is its own test, so one broken map does not hide the others.
The test suite is reopened after the last map.
"""

from __future__ import annotations

import time

import pytest

from common.helpers import play_for, stop_scenario, transform, wait_ready
from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE
from morai_client import ApiError

pytestmark = [pytest.mark.sweep, pytest.mark.public, pytest.mark.maps]

PLAY_SECONDS = 3.0
LOAD_TIMEOUT_S = 600.0


@pytest.fixture(scope="module", autouse=True)
def reopen_test_suite(client, request):
    """OpenMap closes the suite under test; reopen it after the sweep."""
    yield
    stop_scenario(client)
    client.call("OpenSuite", path=DEFAULT_SUITE.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


def _optional(call, unavailable_note: str):
    """Runs call; UNAVAILABLE (no roads, no rendering) is information here, not a failure."""
    try:
        return call()
    except ApiError as e:
        if e.reason_name != "UNAVAILABLE":
            raise
        if e.record is not None:
            e.record.expected_refusal = True
        return None


def test_map(client, map_item, vehicle_model):
    """맵 '{map_item[_id]}' 을 열면 준비 완료가 되고, 화면이 렌더링되며, 도로가 있으면 차량을 차선에 놓고 재생해도 맵 위에 남는다."""
    name = map_item["name"]
    stop_scenario(client)

    with client.step("맵 열기 (로딩 완료까지)"):
        start = time.monotonic()
        answer = client.call("OpenMap", map_name=name)
        assert answer.get("map_name") == name
        status = wait_ready(client, LOAD_TIMEOUT_S)
        assert status.get("mode") == "SCENARIO_MODE_EDIT"
        load_s = time.monotonic() - start

    with client.step(f"요약 확인 (로딩 {load_s:.1f}초)"):
        summary = client.call("GetSimulatorSummary")
        assert summary, "GetSimulatorSummary answered nothing"

    with client.step("메인 화면 캡처"):
        _optional(lambda: client.call("CaptureMainView", width=320, height=180), "렌더링 없음")

    with client.step("도로 데이터 확인"):
        center = client.call("ScreenToWorld", u=0.5, v=0.5).get("hit", {})
        location = center.get("location", {"x": 0, "y": 0, "z": 0})
        roads = _optional(lambda: client.call("GetRoadsNearby", location=location, radius_m=300, max_lanes=5),
                          "도로 데이터 없음")
        if roads is None:
            # Not every map has road data; the rest of the test needs it.
            return
        placement = _optional(lambda: client.call("FindPlacement", random={"seed": 1}), "배치 불가")
        if placement is None:
            return

    pose = placement.get("pose", {})
    loc = pose.get("location", {})
    entity_id = "sweep_map_car"
    with client.step("차선 위에 차량 배치"):
        client.call("CreateEntity", entity_id=entity_id, model_name=vehicle_model,
                    initial_transform=transform(float(loc.get("x", 0)), float(loc.get("y", 0)),
                                                float(loc.get("z", 0)),
                                                float(pose.get("rotation", {}).get("z", 0))))
    try:
        with client.step(f"{PLAY_SECONDS:.0f}초 재생 후 차량이 맵 위에 있는지"):
            play_for(client, PLAY_SECONDS)
            state = client.call("GetEntityState", entity_id=entity_id)
            z = float(state.get("transform", {}).get("location", {}).get("z", 0))
            assert z > float(loc.get("z", 0)) - 5.0, f"the vehicle fell through the map (z {z:.1f})"
    finally:
        with client.step("정리"):
            stop_scenario(client)
            client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
            wait_ready(client)
            client.call("DeleteEntity", entity_id=entity_id)
