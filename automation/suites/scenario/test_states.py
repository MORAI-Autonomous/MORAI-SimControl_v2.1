"""Run states and mode switches (AutomationApi.md chapter 3).

[A] A scenario that ends on its own (SCENARIO_STATE_COMPLETED): not running any more (PAUSE and
STOP answer NOT_RUNNING), ready, and START runs it again (3.4). Needs scenario
"AutomationTest Ends" (a Storyboard StopTrigger) in the fixture suite; skipped until it is there.
[B] A mode switch rebuilds the objects and answers once they are ready (3.5); entity queries answer
afterwards. The old script also sent queries pipelined during the switch to watch the answer order;
ApiClient sends one request at a time, so that observation is not ported.
Ported from SimControl tools/state_check.py (MSVM-3116).
"""

from __future__ import annotations

import time

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO
from common.helpers import expect_error, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

ENDS_SCENARIO = "AutomationTest Ends"
END_TIMEOUT = 60.0
READY_TIMEOUT = 30.0


def control(client, action: str):
    return client.call("ControlScenario", action=f"SCENARIO_ACTION_{action}")


def state(client) -> str:
    return client.call("GetScenarioStatus").get("state", "SCENARIO_STATE_UNSPECIFIED")


@pytest.fixture
def completed(client, suite, scenario_stopped):
    """Selects ENDS_SCENARIO in play mode, runs it until it completes; selects the fixture scenario afterwards."""
    projects = client.call("GetScenarioStatus").get("suite", {}).get("projects", [])
    if not any(p.get("name") == DEFAULT_PROJECT and ENDS_SCENARIO in p.get("scenarios", []) for p in projects):
        pytest.skip(f"needs scenario '{ENDS_SCENARIO}' (ends on its own) in the fixture suite")
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=ENDS_SCENARIO)
    try:
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        control(client, "START")
        assert state(client) == "SCENARIO_STATE_PLAYING"
        deadline = time.time() + END_TIMEOUT
        while state(client) != "SCENARIO_STATE_COMPLETED":
            assert time.time() < deadline, f"'{ENDS_SCENARIO}' did not complete within {END_TIMEOUT:.0f}s"
            time.sleep(0.2)
        yield
    finally:
        stop_scenario(client)
        client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


def test_completed_state(client, completed):
    """스스로 끝난 시나리오는 GetScenarioStatus 와 GetSimulatorSummary 모두 COMPLETED 다."""
    assert state(client) == "SCENARIO_STATE_COMPLETED"
    assert client.call("GetSimulatorSummary").get("scenario_state") == "SCENARIO_STATE_COMPLETED"


@pytest.mark.parametrize("action", ["PAUSE", "STOP"])
def test_completed_is_not_running(client, completed, action):
    """끝난(COMPLETED) 시나리오는 실행 중이 아니므로 {action} 은 NOT_RUNNING 으로 거절한다."""
    expect_error(lambda: control(client, action), "NOT_RUNNING")


def wait_ready(client, timeout=READY_TIMEOUT):
    """Polls GetScenarioStatus until ready is true (a completed scenario may rebuild its objects briefly)."""
    deadline = time.time() + timeout
    while client.call("GetScenarioStatus").get("ready") is not True:
        assert time.time() < deadline, f"not ready within {timeout:.0f}s after completing"
        time.sleep(0.2)


def test_completed_becomes_ready(client, completed):
    """끝난(COMPLETED) 시나리오는 객체를 잠시 다시 만들 수 있지만 곧 ready 가 true 가 되고, 상태는 COMPLETED 로 남는다."""
    wait_ready(client)
    assert state(client) == "SCENARIO_STATE_COMPLETED"


def test_start_again_after_completed(client, completed):
    """끝난 시나리오는 ready 가 된 뒤 다시 START 할 수 있고, 그 뒤 STOP 하면 STOPPED 다 (COMPLETED 가 아님)."""
    with client.step("ready 대기"):
        wait_ready(client)

    with client.step("다시 시작"):
        control(client, "START")
        assert state(client) == "SCENARIO_STATE_PLAYING"

    with client.step("정지"):
        control(client, "STOP")
        assert state(client) == "SCENARIO_STATE_STOPPED"


def test_state_right_after_controls(client, play_mode):
    """START·STOP 은 작업이 끝난 뒤 응답하므로, 응답 직후 상태가 각각 PLAYING·STOPPED 다."""
    with client.step("시작"):
        control(client, "START")
        assert state(client) == "SCENARIO_STATE_PLAYING"

    with client.step("정지"):
        control(client, "STOP")
        assert state(client) == "SCENARIO_STATE_STOPPED"


@pytest.mark.parametrize("start, target", [("PLAY", "EDIT"), ("EDIT", "PLAY")],
                         ids=["PLAY to EDIT", "EDIT to PLAY"])
def test_mode_switch_answers_when_ready(client, suite, scenario_stopped, start, target):
    """{start} 에서 {target} 로 전환하면 객체가 다시 만들어진 뒤 응답하므로, 응답 직후 모드가 바뀌어 있고 ready 이며 엔티티 조회가 된다."""
    with client.step(f"{start} 모드로"):
        client.call("SetScenarioMode", mode=f"SCENARIO_MODE_{start}")

    with client.step(f"{target} 모드로 전환 (편집 버림)"):
        client.call("SetScenarioMode", mode=f"SCENARIO_MODE_{target}", discard_edits=True)

    with client.step("전환 직후 상태와 엔티티 조회"):
        status = client.call("GetScenarioStatus")
        assert status.get("mode") == f"SCENARIO_MODE_{target}"
        assert status.get("ready") is True
        for entity in client.call("ListEntities").get("entities", []):
            client.call("GetEntityState", entity_id=entity["entity_id"])

    # Leave the scenario in play mode, as OpenSuite does.
    client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY", discard_edits=True)
