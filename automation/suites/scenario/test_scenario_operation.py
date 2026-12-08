"""Scenario operation: SelectScenario, SetScenarioMode, ControlScenario, SaveSuite (0x0105xxxx).

Opens the test suite (fixtures/) first and runs its scenario: started, paused, resumed and stopped.
SaveSuite writes only a copy into a temporary folder; the fixture suite is never overwritten. A
save-as makes the copy the open suite, so that test reopens the fixture suite afterwards.
Ported from SimControl tools/scenario_check.py (MSVM-3116); rules from scenario.proto and
AutomationApi.md 3.4 / 3.6.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE
from common.helpers import expect_error, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


def control(client, action: str):
    return client.call("ControlScenario", action=f"SCENARIO_ACTION_{action}")


def state(client) -> str:
    return client.call("GetScenarioStatus").get("state", "SCENARIO_STATE_UNSPECIFIED")


def test_select_first_scenario(client, suite, scenario_stopped):
    """시나리오 이름 없이 프로젝트만 주면 그 프로젝트의 첫 시나리오를 선택한다."""
    project = next(p for p in suite["suite"]["projects"] if p["name"] == DEFAULT_PROJECT)
    try:
        answer = client.call("SelectScenario", project_name=DEFAULT_PROJECT)
        assert answer.get("project_name") == DEFAULT_PROJECT
        assert answer.get("scenario_name") == project["scenarios"][0]
    finally:
        # Back to the fixture's scenario for the tests that follow.
        client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


@pytest.mark.parametrize("fields", [
    {"project_name": "__no_such_project__"},
    {"scenario_name": "__no_such_scenario__"},
], ids=["unknown project", "unknown scenario"])
def test_select_unknown(client, suite, scenario_stopped, fields):
    """없는 프로젝트/시나리오 {fields} 를 선택하면 ENTITY_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("SelectScenario", **fields), "ENTITY_NOT_FOUND")


def test_pause_while_stopped(client, play_mode):
    """실행 중이 아닐 때 PAUSE 는 NOT_RUNNING 으로 거절한다."""
    expect_error(lambda: control(client, "PAUSE"), "NOT_RUNNING")


def test_run_controls(client, play_mode):
    """START 후 PLAYING, 다시 START 는 BUSY, PAUSE 후 PAUSED, RESUME 후 PLAYING, STOP 후 STOPPED."""
    with client.step("시작"):
        control(client, "START")
        assert state(client) == "SCENARIO_STATE_PLAYING"

    with client.step("실행 중 다시 시작은 거절"):
        expect_error(lambda: control(client, "START"), "BUSY")

    with client.step("일시정지"):
        control(client, "PAUSE")
        assert state(client) == "SCENARIO_STATE_PAUSED"

    with client.step("재개"):
        control(client, "RESUME")
        assert state(client) == "SCENARIO_STATE_PLAYING"

    with client.step("정지"):
        control(client, "STOP")
        assert state(client) == "SCENARIO_STATE_STOPPED"


def test_start_in_edit_mode(client, edit_mode):
    """편집 모드에서 START 는 WRONG_MODE 로 거절한다."""
    expect_error(lambda: control(client, "START"), "WRONG_MODE")


def test_switch_edit_to_play(client, edit_mode):
    """편집 모드에서 편집을 유지한 채 플레이 모드로 전환하면 모드가 PLAY 가 되고 준비 완료다."""
    client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
    status = client.call("GetScenarioStatus")
    assert status.get("mode") == "SCENARIO_MODE_PLAY"
    assert status.get("ready") is True


def test_save_while_running(client, play_mode, tmp_path):
    """시나리오 실행 중 SaveSuite 는 BUSY 로 거절한다."""
    with client.step("시작"):
        control(client, "START")

    with client.step("실행 중 저장은 거절"):
        expect_error(lambda: client.call("SaveSuite", path=(tmp_path / "Busy").as_posix()), "BUSY")


def test_save_relative_path(client, play_mode):
    """상대 경로로 SaveSuite 를 요청하면 MALFORMED_REQUEST 로 거절한다."""
    expect_error(lambda: client.call("SaveSuite", path="relative/Suite"), "MALFORMED_REQUEST")


@pytest.fixture
def reopen_suite(client, request):
    """Reopens the suite under test afterwards: a save-as makes the copy the open suite."""
    yield
    stop_scenario(client)
    path = Path(request.config.option.suite)
    client.call("OpenSuite", path=path.as_posix())
    if path.resolve() == DEFAULT_SUITE:
        client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


def test_save_as(client, play_mode, tmp_path, reopen_suite):
    """다른 이름으로 저장은 File > Save As 와 같다: 경로를 작업 폴더로 보고 <경로>/suites/<이름>/<이름>.msuite 에 쓰며, 같은 이름이 있으면 '<이름>(1)' 로 새로 만든다."""
    workspace = tmp_path / "workspace"
    name = client.call("GetScenarioStatus").get("suite", {}).get("name", "")
    local = lambda p: Path(tmp_path).anchor.lower() == p.anchor.lower()  # simulator on this PC

    with client.step("빈 작업 폴더에 저장"):
        answer = client.call("SaveSuite", path=workspace.as_posix())
        written = Path(answer.get("path", ""))
        assert written.parts[-3:] == ("suites", name, f"{name}.msuite"), written
        assert answer.get("suite_name") == name
        if local(written):
            assert written.exists(), f"{written} was not written"

    with client.step("열린 Suite 가 저장한 사본"):
        assert Path(client.call("GetScenarioStatus").get("suite", {}).get("path", "")) == written

    with client.step("같은 작업 폴더에 다시 저장하면 (1)"):
        again = client.call("SaveSuite", path=workspace.as_posix())
        copy = f"{name}(1)"
        written_again = Path(again.get("path", ""))
        assert written_again.parts[-3:] == ("suites", copy, f"{copy}.msuite"), written_again
        assert again.get("suite_name") == copy
        if local(written):
            assert written.exists(), "the first copy was overwritten"
