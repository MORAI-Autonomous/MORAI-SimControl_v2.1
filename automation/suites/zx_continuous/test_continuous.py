"""Continuous: StartContinuousSession, StopContinuousSession, GetContinuousSessionState,
GetContinuousEgoProfiles, LoadContinuousScenarios, CompleteContinuousHandles, ReleaseContinuousHandles,
SetContinuousEgo, RemoveContinuousEgos (0x010C0001-9) and the notifications ContinuousHandleCompleted
(0x010C8001) and ContinuousSessionEnded (0x010C8002).

Starting a session moves the simulator to the Continuous board, so this module lives in
suites/zx_continuous/ to be collected after the scenario suites; its teardown goes back to the
scenario board and reopens the fixture suite. The tests run in order and share one session.

Most tests use the empty fixture scenarios, so they check the commands' answers and refusals.
test_flow_with_scenarios at the end runs a whole session on the "Continuous *" fixture scenarios
(Virtual TestBed 01, the three-lane straight road going north at x 252-259): an Ego driving the middle
lane, a car cutting in from the right lane, a pedestrian darting out from behind a parked car. It loads,
completes and releases them by where the Ego is, and checks that each shows up in the world.
Rules from the Continuous messages in simulator.proto and AutomationApi.md 5.14 (MSVM-3175).
"""

from __future__ import annotations

import struct
import time
from typing import Any, Dict, Tuple

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE
from common.helpers import expect_error, stop_scenario, transform

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

SET_SIMULATOR_MODE = 0x00001003
MODE_SCENARIO = 1
# Stops itself after 3 s of simulation time (Storyboard StopTrigger).
ENDS_SCENARIO = "AutomationTest Ends"
NOTIFICATION_TIMEOUT = 30.0


def state(client) -> Dict[str, Any]:
    return client.call("GetContinuousSessionState")


def handle(client, handle_id: int) -> Dict[str, Any]:
    for entry in state(client).get("handles", []):
        if entry.get("id") == handle_id:
            return entry
    pytest.fail(f"h{handle_id} is not in GetContinuousSessionState")


def back_to_scenario_board(client) -> None:
    """SetSimulatorMode is a legacy opcode (hand-packed uint32 mode); waits until the mode shows."""
    result_code, _detail, _body = client.request_legacy(SET_SIMULATOR_MODE, struct.pack("<I", MODE_SCENARIO))
    assert result_code == 0, f"SetSimulatorMode(SCENARIO) answered result_code {result_code}"
    deadline = time.monotonic() + 60.0
    while client.call("GetSimulatorSummary").get("mode") != "SIMULATOR_MODE_SCENARIO":
        assert time.monotonic() < deadline, "the mode did not become SIMULATOR_MODE_SCENARIO"
        time.sleep(0.5)


@pytest.fixture(scope="module")
def board(client, suite):
    """The fixture suite, stopped, on the scenario board; after the module, no session and the scenario
    board with the fixture suite again."""
    stop_scenario(client)
    yield
    if state(client).get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE":
        client.call("StopContinuousSession")
    back_to_scenario_board(client)
    client.call("OpenSuite", path=DEFAULT_SUITE.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


@pytest.fixture(scope="module")
def session(client, board) -> Dict[str, Any]:
    """Filled by test_start_session: the running session's id."""
    return {}


def running(session) -> str:
    if not session.get("id"):
        pytest.skip("no session: test_start_session did not start one")
    return session["id"]


def test_state_without_session(client, board):
    """GetContinuousSessionState 는 세션 없이도 응답하고, 열린 Suite·Project·시나리오를 알려 준다."""
    answer = state(client)
    assert answer.get("status") == "CONTINUOUS_SESSION_STATUS_IDLE"
    assert not answer.get("session_id")
    assert answer.get("project") == DEFAULT_PROJECT
    assert {DEFAULT_SCENARIO, ENDS_SCENARIO} <= set(answer.get("loadable_scenarios", []))
    assert answer.get("profiles"), "every Suite has a profile (Undefined without a SUT)"


def test_refused_off_board(client, board):
    """Continuous 보드가 아니면 세션 명령은 WRONG_MODE 로 거절된다."""
    expect_error(lambda: client.call("LoadContinuousScenarios", scenarios=[DEFAULT_SCENARIO]), "WRONG_MODE")
    expect_error(lambda: client.call("CompleteContinuousHandles", handles=[1]), "WRONG_MODE")
    expect_error(lambda: client.call("StopContinuousSession"), "WRONG_MODE")


def test_missing_fields(client, board):
    """필수 필드가 비면 MISSING_FIELD."""
    expect_error(lambda: client.call("LoadContinuousScenarios"), "MISSING_FIELD")
    expect_error(lambda: client.call("CompleteContinuousHandles"), "MISSING_FIELD")
    expect_error(lambda: client.call("ReleaseContinuousHandles"), "MISSING_FIELD")
    expect_error(lambda: client.call("SetContinuousEgo"), "MISSING_FIELD")


def test_start_session(client, session):
    """StartContinuousSession 은 세션이 돌기 시작하면 응답하고, 시작 시나리오가 h1 이 된다."""
    answer = client.call("StartContinuousSession", project=DEFAULT_PROJECT, start_scenario=DEFAULT_SCENARIO)
    session["id"] = answer.get("session_id", "")
    assert session["id"]
    assert answer.get("map")
    h1 = answer.get("handle", {})
    assert h1.get("id") == 1 and h1.get("label") == "h1" and h1.get("base") is True
    assert h1.get("state") == "CONTINUOUS_HANDLE_STATE_ACTIVE"
    assert client.call("GetSimulatorSummary").get("mode") == "SIMULATOR_MODE_CONTINUOUS"
    now = state(client)
    assert now.get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE"
    assert now.get("session_id") == session["id"]
    assert now.get("start_scenario") == DEFAULT_SCENARIO
    assert now.get("started_at")


def test_start_again_refused(client, session):
    """세션이 도는 중에 다시 시작하면 BUSY."""
    running(session)
    expect_error(lambda: client.call("StartContinuousSession", start_scenario=DEFAULT_SCENARIO), "BUSY")


def test_wrong_session_id(client, session):
    """다른 session_id 를 주면 NOT_RUNNING 으로 거절되고 아무것도 바뀌지 않는다."""
    running(session)
    before = len(state(client).get("handles", []))
    expect_error(lambda: client.call("LoadContinuousScenarios", session_id="no-such-session",
                                     scenarios=[DEFAULT_SCENARIO]), "NOT_RUNNING")
    assert len(state(client).get("handles", [])) == before


def test_load_and_release(client, session):
    """같은 시나리오를 두 번 로드하면 서로 다른 핸들이 되고, 해제한 핸들은 RELEASED 로 남는다."""
    session_id = running(session)
    answer = client.call("LoadContinuousScenarios", session_id=session_id, scenarios=[DEFAULT_SCENARIO, DEFAULT_SCENARIO])
    ids = [h.get("id") for h in answer.get("handles", [])]
    assert len(ids) == 2 and len(set(ids)) == 2 and 1 not in ids
    last = ids[-1]
    released = client.call("ReleaseContinuousHandles", handles=[last])
    assert [r.get("handle") for r in released.get("released", [])] == [last]
    assert not released.get("session_ending")
    assert handle(client, last).get("state") == "CONTINUOUS_HANDLE_STATE_RELEASED"
    expect_error(lambda: client.call("ReleaseContinuousHandles", handles=[last]), "ENTITY_NOT_FOUND")


def test_load_unknown_scenario(client, session):
    """Project 에 없는 시나리오가 하나라도 있으면 아무것도 로드하지 않는다."""
    running(session)
    before = len(state(client).get("handles", []))
    with pytest.raises(Exception) as info:
        client.call("LoadContinuousScenarios", scenarios=[DEFAULT_SCENARIO, "No Such Scenario"])
    assert "No Such Scenario" in str(info.value)
    assert len(state(client).get("handles", [])) == before


def test_complete_notifies(client, session):
    """CompleteContinuousHandles 는 핸들을 COMPLETED 로 바꾸고 ContinuousHandleCompleted(reason user) 를 보낸다."""
    running(session)
    loaded = client.call("LoadContinuousScenarios", scenarios=[DEFAULT_SCENARIO]).get("handles", [])
    target = loaded[0]["id"]
    client.clear_notifications()
    completed = client.call("CompleteContinuousHandles", handles=[target]).get("completed", [])
    assert [c.get("handle") for c in completed] == [target]
    event = client.wait_notification("ContinuousHandleCompleted", NOTIFICATION_TIMEOUT,
                                     lambda e: e.get("handle") == target)
    assert event is not None, "no ContinuousHandleCompleted for the completed handle"
    assert event.get("reason") == "user"
    now = handle(client, target)
    assert now.get("state") == "CONTINUOUS_HANDLE_STATE_COMPLETED"
    assert now.get("completion_reason") == "user"
    expect_error(lambda: client.call("CompleteContinuousHandles", handles=[target]), "UNSPECIFIED")


def test_stop_trigger_completes(client, session):
    """StopTrigger 가 발동한 핸들은 COMPLETED(stop_trigger) 가 되고 알림이 온다. 세션은 계속 돈다."""
    running(session)
    client.clear_notifications()
    loaded = client.call("LoadContinuousScenarios", scenarios=[ENDS_SCENARIO]).get("handles", [])
    target = loaded[0]["id"]
    event = client.wait_notification("ContinuousHandleCompleted", NOTIFICATION_TIMEOUT,
                                     lambda e: e.get("handle") == target)
    assert event is not None, f"{ENDS_SCENARIO} did not complete in {NOTIFICATION_TIMEOUT:.0f} s"
    assert event.get("reason") == "stop_trigger"
    assert handle(client, target).get("completion_reason") == "stop_trigger"
    assert state(client).get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE"


def test_ego_refusals(client, session):
    """Ego 가 없는 세션: 프로파일 조회는 되고, 없는 프로파일·없는 Ego·매핑 밖 이름은 거절된다."""
    running(session)
    profiles = client.call("GetContinuousEgoProfiles").get("profiles", [])
    assert profiles and not any(p.get("active") for p in profiles)
    expect_error(lambda: client.call("GetContinuousEgoProfiles", profiles=["No Such Profile"]), "ENTITY_NOT_FOUND")
    expect_error(lambda: client.call("RemoveContinuousEgos"), "ENTITY_NOT_FOUND")
    with pytest.raises(Exception) as info:
        client.call("SetContinuousEgo", profile=profiles[0]["profile"], name="NoSuchEgoName",
                    pose={"x": 0.0, "y": 0.0, "heading_deg": 0.0}, expect="CONTINUOUS_SET_EGO_EXPECT_SPAWN")
    assert "[ego_name_not_mapped]" in str(info.value) or "[invalid_argument]" in str(info.value)
    assert not state(client).get("egos")


def test_stop_session_notifies(client, session):
    """StopContinuousSession 은 종료 정보로 응답하고 ContinuousSessionEnded 를 보낸다. 상태 조회에도 남는다."""
    session_id = running(session)
    client.clear_notifications()
    ended = client.call("StopContinuousSession", session_id=session_id).get("ended", {})
    assert ended.get("session_id") == session_id
    assert ended.get("end_reason") == "user"
    event = client.wait_notification("ContinuousSessionEnded", NOTIFICATION_TIMEOUT,
                                     lambda e: e.get("session_id") == session_id)
    assert event is not None, "no ContinuousSessionEnded"
    now = state(client)
    assert now.get("status") == "CONTINUOUS_SESSION_STATUS_IDLE"
    assert now.get("last_ended", {}).get("session_id") == session_id
    session["id"] = ""
    expect_error(lambda: client.call("StopContinuousSession"), "NOT_RUNNING")


def test_release_base_ends_session(client, board):
    """h1 을 해제하면 세션이 끝나고 ContinuousSessionEnded(base_released) 가 온다."""
    session_id = client.call("StartContinuousSession", start_scenario=DEFAULT_SCENARIO).get("session_id", "")
    client.clear_notifications()
    released = client.call("ReleaseContinuousHandles", session_id=session_id, handles=[1])
    assert released.get("session_ending") is True
    event = client.wait_notification("ContinuousSessionEnded", NOTIFICATION_TIMEOUT,
                                     lambda e: e.get("session_id") == session_id)
    assert event is not None, "no ContinuousSessionEnded after releasing h1"
    assert event.get("end_reason") == "base_released"
    assert state(client).get("status") == "CONTINUOUS_SESSION_STATUS_IDLE"


# --- A whole session on the "Continuous *" fixture scenarios ----------------------------------------------

FLOW_BASE, FLOW_CUTIN, FLOW_PED = "Continuous Base", "Continuous CutIn", "Continuous Pedestrian"
LANE_R2_X = 255.7           # the Ego's lane; the cut-in car comes from R3 (x 259.3)
LOAD_CUTIN_AT_Y = -90.0     # the car waits at y 0 and starts when the Ego is 60 m away
DONE_CUTIN_GAP = 40.0       # the car speeds away after cutting in; done once this far ahead
LOAD_PED_AT_Y = 100.0       # the pedestrian (y 185.5) darts out when the Ego is 30 m away
DONE_PED_AT_Y = 210.0
FLOW_TIMEOUT = 120.0


def flow_positions(client) -> Dict[str, Tuple[float, float]]:
    """World entity id -> (x, y) in the map frame."""
    out = {}
    for e in client.call("ListEntities").get("entities", []):
        loc = e.get("transform", {}).get("location", {})
        out[e.get("entity_id", "")] = (loc.get("x", 0.0), loc.get("y", 0.0))
    return out


def complete_and_release(client, handle_id: int) -> list:
    """Completes then releases a handle; the entities it removed."""
    client.clear_notifications()
    client.call("CompleteContinuousHandles", handles=[handle_id])
    event = client.wait_notification("ContinuousHandleCompleted", NOTIFICATION_TIMEOUT,
                                     lambda e: e.get("handle") == handle_id)
    assert event is not None and event.get("reason") == "user", f"h{handle_id}: no ContinuousHandleCompleted (user)"
    released = client.call("ReleaseContinuousHandles", handles=[handle_id]).get("released", [])
    return released[0].get("removed_entities", []) if released else []


def test_flow_with_scenarios(client, board):
    """시나리오를 Ego 위치에 맞춰 불러오고 끝내는 세션 한 번: 끼어들기·보행자가 실제로 발현되고, 완료·해제·Ego 명령이 이어진다."""
    names = state(client).get("loadable_scenarios", [])
    if not {FLOW_BASE, FLOW_CUTIN, FLOW_PED} <= set(names):
        pytest.skip("the fixture project has no Continuous * scenarios (open the fixture suite)")
    session_id = client.call("StartContinuousSession", start_scenario=FLOW_BASE).get("session_id", "")
    assert session_id
    try:
        run_flow(client, session_id)
    finally:
        if state(client).get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE":
            client.call("StopContinuousSession")


def run_flow(client, session_id: str) -> None:
    h_cut = h_ped = 0
    cut_in_seen = ped_crossed = cut_done = ped_done = False
    ego_speed_after_cut = []
    removed_cut, removed_ped = [], []
    start_y = flow_positions(client).get("Ego", (0.0, 0.0))[1]
    deadline = time.monotonic() + FLOW_TIMEOUT
    while not (cut_done and ped_done) and time.monotonic() < deadline:
        pos = flow_positions(client)
        assert "Ego" in pos, "the session lost its Ego"
        ego_y = pos["Ego"][1]
        npc = pos.get(f"h{h_cut}:NPC_CutIn")
        ped = pos.get(f"h{h_ped}:Ped_Dart")

        if not h_cut and ego_y >= LOAD_CUTIN_AT_Y:
            h_cut = client.call("LoadContinuousScenarios", session_id=session_id,
                                scenarios=[FLOW_CUTIN]).get("handles", [{}])[0].get("id", 0)
            assert f"h{h_cut}:NPC_CutIn" in flow_positions(client), "the cut-in car did not show up on load"
        if npc and abs(npc[0] - LANE_R2_X) < 1.2 and npc[1] > ego_y:
            cut_in_seen = True
        if cut_in_seen and not cut_done:
            ego_speed_after_cut.append(client.call("GetEntityState", entity_id="Ego").get("speed_mps", 0.0))
        if cut_in_seen and not cut_done and npc and npc[1] - ego_y >= DONE_CUTIN_GAP:
            removed_cut = complete_and_release(client, h_cut)
            cut_done = True
        if not h_ped and ego_y >= LOAD_PED_AT_Y:
            h_ped = client.call("LoadContinuousScenarios", session_id=session_id,
                                scenarios=[FLOW_PED]).get("handles", [{}])[0].get("id", 0)
        if ped and ped[0] <= LANE_R2_X + 1.0:
            ped_crossed = True
        if h_ped and not ped_done and ego_y >= DONE_PED_AT_Y:
            removed_ped = complete_and_release(client, h_ped)
            ped_done = True
        time.sleep(0.5)

    assert start_y < LOAD_CUTIN_AT_Y, "the Ego did not start before the cut-in point"
    assert cut_in_seen, "the car did not cut into the Ego's lane"
    assert ego_speed_after_cut and min(ego_speed_after_cut) < 7.0,         f"the Ego did not slow down behind the car (lowest {min(ego_speed_after_cut or [0]):.1f} m/s)"
    assert cut_done, f"the car did not get {DONE_CUTIN_GAP:.0f} m ahead in {FLOW_TIMEOUT:.0f} s"
    assert f"h{h_cut}:NPC_CutIn" in removed_cut
    assert ped_crossed, "the pedestrian did not dart into the Ego's lane"
    assert ped_done, f"the Ego did not get past the pedestrian (y {DONE_PED_AT_Y:.0f}) in {FLOW_TIMEOUT:.0f} s"
    assert {f"h{h_ped}:Ped_Dart", f"h{h_ped}:Parked_Car"} <= set(removed_ped)
    assert not any(k.startswith((f"h{h_cut}:", f"h{h_ped}:")) for k in flow_positions(client)),         "released entities are still in the world"

    # The Ego: read it, move it back to the start, remove it; the session goes on without one
    profiles = client.call("GetContinuousEgoProfiles", session_id=session_id).get("profiles", [])
    active = [p for p in profiles if p.get("active")]
    assert active and active[0].get("speed_mps", 0) > 1.0, f"no driving Ego in GetContinuousEgoProfiles: {profiles}"
    moved = client.call("SetContinuousEgo", session_id=session_id, profile=active[0]["profile"],
                        pose={"x": LANE_R2_X, "y": -130.0, "heading_deg": 90.0},
                        expect="CONTINUOUS_SET_EGO_EXPECT_UPDATE")
    assert moved.get("action") == "CONTINUOUS_SET_EGO_ACTION_UPDATED"
    time.sleep(1.0)
    assert flow_positions(client)["Ego"][1] < -100.0, "SetContinuousEgo did not move the Ego"
    # No z given: the road's height there (TestBed roads lie at about 0 m), not the first thing hit from above
    ego_z = next(e for e in client.call("ListEntities").get("entities", []) if e.get("entity_id") == "Ego")
    ego_z = ego_z.get("transform", {}).get("location", {}).get("z", 0.0)
    assert abs(ego_z) < 2.0, f"SetContinuousEgo without z put the Ego at z {ego_z:.1f}, not on the road"
    # Moved, it stops there (speed 0) and its driver starts over from the new place: it stays put, facing north, with
    # no steering for the old place's route (before, it turned toward the old route's next junction)
    samples = []
    for _ in range(6):
        time.sleep(0.5)
        ego_now = next(e for e in client.call("ListEntities").get("entities", []) if e.get("entity_id") == "Ego")
        tr = ego_now.get("transform", {})
        samples.append((tr.get("location", {}).get("x", 0.0), tr.get("location", {}).get("y", 0.0),
                        tr.get("rotation", {}).get("z", 0.0)))
    assert all(abs(x - LANE_R2_X) < 1.0 and abs(y + 130.0) < 2.0 for x, y, _ in samples), \
        f"the Ego did not stay where SetContinuousEgo put it: {samples}"
    assert all(abs(yaw - 90.0) < 5.0 for _, _, yaw in samples), f"the Ego turned after SetContinuousEgo: {samples}"
    assert client.call("RemoveContinuousEgos", session_id=session_id).get("removed") == ["Ego"]
    after = state(client)
    assert after.get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE" and not after.get("egos")

    client.clear_notifications()
    ended = client.call("StopContinuousSession", session_id=session_id).get("ended", {})
    assert ended.get("end_reason") == "user"
    assert client.wait_notification("ContinuousSessionEnded", NOTIFICATION_TIMEOUT,
                                     lambda e: e.get("session_id") == session_id) is not None


def first_model(client, entity_type: str) -> str:
    objects = client.call("GetObjectCatalog", types=[entity_type]).get("objects", [])
    if not objects:
        pytest.skip(f"no {entity_type} model in GetObjectCatalog")
    return objects[0]["name"]


def test_objects_in_session(client, board, vehicle_model):
    """세션 중 CreateEntity·DeleteEntity (MSVM-3205): 보행자·장애물도 세션 객체로 추가되고, 겹치는 차량은 빠지며, 시나리오(핸들) 객체는 지울 수 없다."""
    names = state(client).get("loadable_scenarios", [])
    if not {FLOW_BASE, FLOW_CUTIN} <= set(names):
        pytest.skip("the fixture project has no Continuous * scenarios (open the fixture suite)")
    if state(client).get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE":
        client.call("StopContinuousSession")
    session_id = client.call("StartContinuousSession", start_scenario=FLOW_BASE).get("session_id", "")
    try:
        # A pedestrian and an obstacle by the road ahead: refused while playing outside a session, added here
        added = []
        for entity_type, (x, y) in (("ENTITY_TYPE_PEDESTRIAN", (262.5, 0.0)), ("ENTITY_TYPE_OBSTACLE", (263.0, -20.0))):
            answer = client.call("CreateEntity", model_name=first_model(client, entity_type),
                                 initial_transform=transform(x, y, 0.0, 90.0))
            assert answer.get("entity_id") and not answer.get("persistent")
            added.append(answer["entity_id"])
        listed = {e.get("entity_id") for e in client.call("ListEntities").get("entities", [])}
        assert set(added) <= listed

        # A vehicle on top of the Ego is left out: an existing entity is never moved
        ego = next(e for e in client.call("ListEntities").get("entities", []) if e.get("entity_id") == "Ego")
        loc = ego.get("transform", {}).get("location", {})
        refusal = expect_error(lambda: client.call("CreateEntity", model_name=vehicle_model,
                                                   initial_transform=transform(loc.get("x", 0), loc.get("y", 0), 0.0, 90.0)),
                               "UNSPECIFIED")
        assert "[object_overlap]" in refusal.message

        # A loaded scenario's entity goes with its handle, not one by one
        handle_id = client.call("LoadContinuousScenarios", scenarios=[FLOW_CUTIN]).get("handles", [{}])[0].get("id", 0)
        refusal = expect_error(lambda: client.call("DeleteEntity", entity_id=f"h{handle_id}:NPC_CutIn"), "WRONG_MODE")
        assert "[handle_owned]" in refusal.message

        # The session's own objects are deleted one by one
        for name in added:
            client.call("DeleteEntity", entity_id=name)
        listed = {e.get("entity_id") for e in client.call("ListEntities").get("entities", [])}
        assert not set(added) & listed
        assert f"h{handle_id}:NPC_CutIn" in listed
    finally:
        client.call("StopContinuousSession", session_id=session_id)


def test_environment_in_session(client, board):
    """세션 중 SetEnvironment (MSVM-3052): 세션 동안만 적용되고 세션 로그에 출처 api 로 남는다."""
    if state(client).get("status") == "CONTINUOUS_SESSION_STATUS_ACTIVE":
        client.call("StopContinuousSession")
    session_id = client.call("StartContinuousSession", start_scenario=DEFAULT_SCENARIO).get("session_id", "")
    try:
        answer = client.call("SetEnvironment", hour=20, minute=15)
        assert answer.get("scope") == "ENVIRONMENT_SCOPE_SESSION"
        assert answer.get("applied", {}).get("hour") == 20
        assert state(client).get("last_environment_source") == "api"
    finally:
        client.call("StopContinuousSession", session_id=session_id)
