"""Names: Rename (0x01050007) of the open suite, a project and a scenario (MSVM-3138).

Rename changes the name in the simulator only; nothing is saved here. Every test renames back in its
teardown, so the fixture suite keeps its names for the tests that follow.
Rules from RenameRequest in scenario.proto and AutomationApi.md 3.6.
"""

from __future__ import annotations

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO
from common.helpers import expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


def status(client) -> dict:
    return client.call("GetScenarioStatus")


def rename(client, target: str, new_name: str, **fields) -> dict:
    return client.call("Rename", target=f"RENAME_TARGET_{target}", new_name=new_name, **fields)


def project_info(client, name: str) -> dict:
    projects = status(client).get("suite", {}).get("projects", [])
    return next((p for p in projects if p.get("name") == name), {})


def test_rename_suite(client, suite, scenario_stopped):
    """Suite 이름을 바꾸면 응답과 GetScenarioStatus 에 새 이름이 나오고, 같은 이름으로 다시 바꾸면 그대로 성공한다."""
    old = status(client).get("suite", {}).get("name", "")
    new = f"{old} Renamed"
    try:
        with client.step("이름 변경"):
            assert rename(client, "SUITE", new).get("suite_name") == new
            assert status(client).get("suite", {}).get("name") == new
        with client.step("같은 이름"):
            assert rename(client, "SUITE", new).get("suite_name") == new
    finally:
        rename(client, "SUITE", old)


def test_rename_project(client, suite, scenario_stopped):
    """현재 Project 를 이름 없이 지정해 바꾸면 Suite 의 Project 목록에 새 이름이 나온다."""
    new = f"{DEFAULT_PROJECT} Renamed"
    try:
        answer = rename(client, "PROJECT", new)
        assert answer.get("project_name") == new
        assert project_info(client, new), f"{new} is not in the suite"
        assert not project_info(client, DEFAULT_PROJECT)
    finally:
        rename(client, "PROJECT", DEFAULT_PROJECT, project_name=new)


def test_rename_scenario(client, suite, scenario_stopped):
    """현재 Scenario 를 이름 없이 지정해 바꾸면 선택된 Scenario 이름과 Project 의 목록이 바뀐다."""
    new = f"{DEFAULT_SCENARIO} Renamed"
    try:
        answer = rename(client, "SCENARIO", new)
        assert answer.get("project_name") == DEFAULT_PROJECT
        assert answer.get("scenario_name") == new
        assert status(client).get("scenario_name") == new
        assert new in project_info(client, DEFAULT_PROJECT).get("scenarios", [])
    finally:
        rename(client, "SCENARIO", DEFAULT_SCENARIO, project_name=DEFAULT_PROJECT, scenario_name=new)


def test_rename_case_only(client, suite, scenario_stopped):
    """대소문자만 다른 이름으로 바꾸는 것은 자기 자신과의 중복이 아니므로 허용한다."""
    new = DEFAULT_SCENARIO.upper()
    try:
        assert rename(client, "SCENARIO", new).get("scenario_name") == new
    finally:
        rename(client, "SCENARIO", DEFAULT_SCENARIO, project_name=DEFAULT_PROJECT, scenario_name=new)


def test_rename_scenario_in_use(client, suite, scenario_stopped):
    """같은 Project 의 다른 Scenario 이름(대소문자 무시)으로 바꾸면 NAME_IN_USE 로 거절한다."""
    others = [s for s in project_info(client, DEFAULT_PROJECT).get("scenarios", []) if s != DEFAULT_SCENARIO]
    if not others:
        pytest.skip(f"'{DEFAULT_PROJECT}' has only one scenario")
    expect_error(lambda: rename(client, "SCENARIO", others[0].lower(), project_name=DEFAULT_PROJECT,
                                scenario_name=DEFAULT_SCENARIO), "NAME_IN_USE")


@pytest.mark.parametrize("new_name, reason", [
    ("", "MISSING_FIELD"),
    ("bad/name", "MALFORMED_REQUEST"),
    (" edge", "MALFORMED_REQUEST"),
    ("x" * 80, "MALFORMED_REQUEST"),
], ids=["empty", "slash", "edge space", "too long with extension"])
def test_rename_invalid_name(client, suite, scenario_stopped, new_name, reason):
    """이름 규칙(80자·확장자 포함, 허용 문자, 앞뒤 공백)을 어긴 이름 `{new_name}` 은 {reason} 으로 거절한다."""
    expect_error(lambda: rename(client, "SCENARIO", new_name), reason)


def test_rename_unknown(client, suite, scenario_stopped):
    """없는 Project / Scenario 를 바꾸려 하면 ENTITY_NOT_FOUND 로 거절한다."""
    with client.step("없는 Project"):
        expect_error(lambda: rename(client, "PROJECT", "X", project_name="__no_such_project__"), "ENTITY_NOT_FOUND")
    with client.step("없는 Scenario"):
        expect_error(lambda: rename(client, "SCENARIO", "X", project_name=DEFAULT_PROJECT,
                                    scenario_name="__no_such_scenario__"), "ENTITY_NOT_FOUND")


def test_rename_no_target(client, suite, scenario_stopped):
    """target 을 주지 않으면 MISSING_FIELD 로 거절한다."""
    expect_error(lambda: client.call("Rename", new_name="X"), "MISSING_FIELD")


def test_rename_while_running(client, play_mode):
    """시나리오 실행 중 Rename 은 BUSY 로 거절한다."""
    with client.step("시작"):
        client.call("ControlScenario", action="SCENARIO_ACTION_START")
    with client.step("실행 중 이름 변경은 거절"):
        expect_error(lambda: rename(client, "SUITE", "Busy"), "BUSY")
