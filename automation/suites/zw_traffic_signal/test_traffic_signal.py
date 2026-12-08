"""Traffic signals: GetTrafficSignals, SetIntersectionPhase, FixTrafficLight, ReleaseTrafficLight (0x010E0001-4).

Rules from the Traffic signals messages in simulator.proto and AutomationApi.md 5.16 (MSVM-3200).
The fixture map (the test bed) has no signal intersections: the first tests use it for what needs none. The
rest open --signal-map (dt_su_kcity, KATRI, by default) with OpenMap, which replaces the open suite, so this module reopens
the fixture suite when it is done (as suites/zz_map does).
"""

from __future__ import annotations

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE, set_mode
from common.helpers import expect_error, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


def signals(client, **kwargs) -> list:
    return client.call("GetTrafficSignals", **kwargs).get("intersections", [])


def state_of(bulbs: list) -> list:
    return [b.get("light_state", "LIGHT_STATE_UNSPECIFIED") for b in bulbs]


# ── The fixture map: no signal intersections ────────────────────────────────────


def test_fixture_map_has_none(client, suite):
    """신호 교차로가 없는 맵(테스트베드)에서는 빈 목록이고, 없는 교차로 id 는 SIGNAL_NOT_FOUND."""
    assert signals(client) == []
    expect_error(lambda: client.call("GetTrafficSignals", intersection_ids=["__no_such_intersection__"]),
                 "SIGNAL_NOT_FOUND")


def test_changes_refused_while_editing(client, edit_mode):
    """편집 중에는 바꾸는 세 명령 모두 WRONG_MODE (시작할 때 맵의 신호 계획으로 돌아가므로)."""
    expect_error(lambda: client.call("SetIntersectionPhase", intersection_id="any", phase_id="any"), "WRONG_MODE")
    expect_error(lambda: client.call("FixTrafficLight", light_id="any",
                                     bulbs=[{"light_state": "LIGHT_STATE_ON"}]), "WRONG_MODE")
    expect_error(lambda: client.call("ReleaseTrafficLight", light_id="any"), "WRONG_MODE")


def test_missing_fields(client, play_mode):
    """빠진 id·전구는 MISSING_FIELD, 없는 id 는 SIGNAL_NOT_FOUND."""
    expect_error(lambda: client.call("SetIntersectionPhase", intersection_id="any"), "MISSING_FIELD")
    expect_error(lambda: client.call("FixTrafficLight", light_id="any"), "MISSING_FIELD")
    expect_error(lambda: client.call("ReleaseTrafficLight"), "MISSING_FIELD")
    expect_error(lambda: client.call("SetIntersectionPhase", intersection_id="__none__", phase_id="1"), "SIGNAL_NOT_FOUND")
    expect_error(lambda: client.call("ReleaseTrafficLight", light_id="__none__"), "SIGNAL_NOT_FOUND")


# ── A map with signals ──────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def signal_map(client, request):
    """--signal-map opened (OpenMap) in SCENARIO_MODE_PLAY; the fixture suite is reopened afterwards."""
    wanted = request.config.option.signal_map
    names = [m.get("name") for m in client.call("GetMapCatalog").get("maps", [])]
    if wanted not in names:
        pytest.skip(f"map '{wanted}' is not in GetMapCatalog (--signal-map)")
    stop_scenario(client)
    client.call("OpenMap", map_name=wanted)
    if not signals(client):
        pytest.skip(f"map '{wanted}' has no signal intersections (--signal-map)")
    yield wanted
    stop_scenario(client)
    client.call("OpenSuite", path=DEFAULT_SUITE.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


@pytest.fixture
def playing(client, signal_map):
    """SCENARIO_MODE_PLAY, stopped; every fixed light released again afterwards."""
    set_mode(client, "PLAY")
    yield
    for intersection in signals(client):
        for light_id in intersection.get("fixed_light_ids", []):
            client.call("ReleaseTrafficLight", light_id=light_id)


def multi_phase(client) -> dict:
    """An intersection with at least two phases, with its table."""
    for intersection in signals(client, include_phase_table=True):
        if len(intersection.get("phases", [])) >= 2:
            return intersection
    pytest.skip("no intersection with two phases or more")


def test_list_and_table(client, signal_map):
    """교차로마다 현재 phase·경과/남은 시간·전구를 알려 주고, include_phase_table 이면 phase 표도 준다."""
    listed = signals(client)
    ids = [i["intersection_id"] for i in listed]
    assert ids == sorted(ids)
    assert all("phases" not in i for i in listed)
    for intersection in signals(client, include_phase_table=True):
        phases = intersection.get("phases", [])
        assert phases, intersection["intersection_id"]
        index = intersection.get("phase_index", 0)
        assert phases[index]["phase_id"] == intersection.get("phase_id")
        assert intersection.get("elapsed_s", 0.0) <= phases[index].get("duration_s", 0.0) + 0.1
        lights = [l["idx"] for l in intersection.get("lights", [])]
        assert lights and lights == sorted(lights)
        assert all(l.get("light_units") for l in intersection["lights"])
        # Every phase lists the same lights. A phase can last 0 s in the map data (KATRI has some), the cycle cannot
        for phase in phases:
            assert phase.get("duration_s", 0.0) >= 0.0
            assert [l["idx"] for l in phase.get("lights", [])] == lights
        assert sum(p.get("duration_s", 0.0) for p in phases) > 0.0
    one = ids[0]
    assert [i["intersection_id"] for i in signals(client, intersection_ids=[one])] == [one]


def test_set_phase(client, playing):
    """다른 phase 로 옮기면 그 phase 의 시작(경과 거의 0)이 되고, 조회에도 같은 phase 로 보인다."""
    intersection = multi_phase(client)
    current = intersection.get("phase_index", 0)
    target = intersection["phases"][(current + 1) % len(intersection["phases"])]
    state = client.call("SetIntersectionPhase", intersection_id=intersection["intersection_id"],
                        phase_id=target["phase_id"]).get("state", {})
    assert state.get("phase_id") == target["phase_id"]
    assert state.get("elapsed_s", 0.0) < 1.0
    assert state.get("table_version") == intersection.get("table_version")
    again = signals(client, intersection_ids=[intersection["intersection_id"]])[0]
    assert again.get("phase_id") == target["phase_id"]
    expect_error(lambda: client.call("SetIntersectionPhase", intersection_id=intersection["intersection_id"],
                                     phase_id="__no_such_phase__"), "SIGNAL_NOT_FOUND")


def test_fix_and_release(client, playing):
    """고정하면 모든 phase 에서 그 상태가 되고(표 버전 바뀜, fixed_light_ids), 해제하면 원래 표로 돌아간다."""
    intersection = multi_phase(client)
    intersection_id = intersection["intersection_id"]
    light = intersection["lights"][0]
    light_id = light["idx"]
    original = {p["phase_id"]: state_of(next(l for l in p["lights"] if l["idx"] == light_id)["light_units"])
                for p in intersection["phases"]}
    # Every bulb off but the first, which flashes: a state the plan is unlikely to have
    bulbs = [dict(b, light_state="LIGHT_STATE_OFF") for b in light["light_units"]]
    bulbs[0]["light_state"] = "LIGHT_STATE_FLASHING1"

    fixed = client.call("FixTrafficLight", light_id=light_id, bulbs=bulbs)
    assert fixed.get("intersection_id") == intersection_id
    assert state_of(fixed.get("light", {}).get("light_units", [])) == state_of(bulbs)
    after = signals(client, intersection_ids=[intersection_id], include_phase_table=True)[0]
    assert light_id in after.get("fixed_light_ids", [])
    assert after.get("table_version") != intersection.get("table_version")
    for phase in after["phases"]:
        shown = next(l for l in phase["lights"] if l["idx"] == light_id)
        assert state_of(shown["light_units"]) == state_of(bulbs), phase["phase_id"]

    released = client.call("ReleaseTrafficLight", light_id=light_id)
    assert released.get("was_fixed") is True
    back = signals(client, intersection_ids=[intersection_id], include_phase_table=True)[0]
    assert light_id not in back.get("fixed_light_ids", [])
    for phase in back["phases"]:
        shown = next(l for l in phase["lights"] if l["idx"] == light_id)
        assert state_of(shown["light_units"]) == original[phase["phase_id"]], phase["phase_id"]

    again = client.call("ReleaseTrafficLight", light_id=light_id)
    assert again.get("was_fixed", False) is False


def test_fix_refusals(client, playing):
    """전구 수가 다르거나 종류·색을 바꾸거나 상태를 비우면 OUT_OF_RANGE, 없는 신호등은 SIGNAL_NOT_FOUND."""
    intersection = signals(client)[0]
    light = intersection["lights"][0]
    bulbs = [dict(b) for b in light["light_units"]]
    expect_error(lambda: client.call("FixTrafficLight", light_id=light["idx"], bulbs=bulbs + bulbs[:1]), "OUT_OF_RANGE")
    repainted = [dict(b) for b in bulbs]
    repainted[0]["light_color"] = ("LIGHT_COLOR_RED" if bulbs[0].get("light_color") != "LIGHT_COLOR_RED"
                                   else "LIGHT_COLOR_GREEN")
    expect_error(lambda: client.call("FixTrafficLight", light_id=light["idx"], bulbs=repainted), "OUT_OF_RANGE")
    no_state = [dict(b) for b in bulbs]
    no_state[0].pop("light_state", None)
    expect_error(lambda: client.call("FixTrafficLight", light_id=light["idx"], bulbs=no_state), "OUT_OF_RANGE")
    expect_error(lambda: client.call("FixTrafficLight", light_id="__no_such_light__", bulbs=bulbs), "SIGNAL_NOT_FOUND")
    assert light["idx"] not in signals(client, intersection_ids=[intersection["intersection_id"]])[0].get("fixed_light_ids", [])


def test_kept_until_stop(client, playing):
    """시작 전에 고정한 신호등은 실행 내내 유지되고, 정지하면 맵의 신호 계획으로 돌아간다."""
    intersection_id = signals(client)[0]["intersection_id"]
    light = signals(client)[0]["lights"][0]
    bulbs = [dict(b, light_state="LIGHT_STATE_OFF") for b in light["light_units"]]
    client.call("FixTrafficLight", light_id=light["idx"], bulbs=bulbs)
    client.call("ControlScenario", action="SCENARIO_ACTION_START")
    try:
        running = signals(client, intersection_ids=[intersection_id])[0]
        assert light["idx"] in running.get("fixed_light_ids", [])
    finally:
        stop_scenario(client)
    stopped = signals(client, intersection_ids=[intersection_id])[0]
    assert light["idx"] not in stopped.get("fixed_light_ids", [])
