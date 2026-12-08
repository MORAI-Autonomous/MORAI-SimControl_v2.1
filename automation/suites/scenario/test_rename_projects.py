"""Names with several projects: Rename (0x01050007) in a suite of two projects (MSVM-3138).

The fixture workspace is copied to a temporary folder and a second project, a copy of the fixture
project, is added to the copied suite; both projects hold scenarios of the same names. The copy is
opened for this module and the fixture suite is reopened afterwards. Nothing is saved.
Rules from RenameRequest in scenario.proto.
"""

from __future__ import annotations

import json
import shutil

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE, FIXTURE_WORKSPACE
from common.helpers import expect_error, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

SECOND_PROJECT = f"{DEFAULT_PROJECT} B"


def rename(client, target: str, new_name: str, **fields) -> dict:
    return client.call("Rename", target=f"RENAME_TARGET_{target}", new_name=new_name, **fields)


def projects(client) -> dict:
    """Project name -> its scenario names, in suite order."""
    listed = client.call("GetScenarioStatus").get("suite", {}).get("projects", [])
    return {p.get("name"): p.get("scenarios", []) for p in listed}


@pytest.fixture(scope="module")
def two_projects(client, suite, tmp_path_factory):
    """Opens a copy of the fixture suite with a second project, selecting the first one's scenario."""
    workspace = tmp_path_factory.mktemp("rename_projects") / "workspace"
    shutil.copytree(FIXTURE_WORKSPACE, workspace)

    source = workspace / "projects" / DEFAULT_PROJECT
    target = workspace / "projects" / SECOND_PROJECT
    shutil.copytree(source, target)
    (target / f"{DEFAULT_PROJECT}.mproj").rename(target / f"{SECOND_PROJECT}.mproj")

    suite_file = workspace / DEFAULT_SUITE.relative_to(FIXTURE_WORKSPACE)
    data = json.loads(suite_file.read_text(encoding="utf-8"))
    data["projects"].append({"name": SECOND_PROJECT, "link": "",
                             "path": f"projects/{SECOND_PROJECT}/{SECOND_PROJECT}.mproj"})
    suite_file.write_text(json.dumps(data, ensure_ascii=False, indent="\t"), encoding="utf-8")

    stop_scenario(client)
    client.call("OpenSuite", path=suite_file.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)
    yield
    stop_scenario(client)
    client.call("OpenSuite", path=DEFAULT_SUITE.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


def test_two_projects_opened(client, two_projects):
    """복사본 Suite 에 두 Project 가 같은 이름의 Scenario 를 들고 열린다."""
    listed = projects(client)
    assert list(listed) == [DEFAULT_PROJECT, SECOND_PROJECT], list(listed)
    assert DEFAULT_SCENARIO in listed[SECOND_PROJECT]


def test_rename_other_project(client, two_projects):
    """선택되지 않은 Project 를 이름으로 지정해 바꾸면 그 Project 만 바뀌고 선택은 그대로다."""
    new = f"{SECOND_PROJECT} Renamed"
    try:
        assert rename(client, "PROJECT", new, project_name=SECOND_PROJECT).get("project_name") == new
        assert list(projects(client)) == [DEFAULT_PROJECT, new]
        status = client.call("GetScenarioStatus")
        assert status.get("project_name") == DEFAULT_PROJECT
        assert status.get("scenario_name") == DEFAULT_SCENARIO
    finally:
        rename(client, "PROJECT", SECOND_PROJECT, project_name=new)


def test_rename_project_in_use(client, two_projects):
    """다른 Project 의 이름(대소문자 무시)으로 바꾸면 NAME_IN_USE 로 거절한다."""
    expect_error(lambda: rename(client, "PROJECT", SECOND_PROJECT.upper(), project_name=DEFAULT_PROJECT),
                 "NAME_IN_USE")


def test_rename_scenario_of_other_project(client, two_projects):
    """다른 Project 의 같은 이름 Scenario 를 바꾸면 그 Project 의 것만 바뀌고 선택된 Scenario 는 그대로다."""
    new = f"{DEFAULT_SCENARIO} B"
    try:
        answer = rename(client, "SCENARIO", new, project_name=SECOND_PROJECT, scenario_name=DEFAULT_SCENARIO)
        assert answer.get("project_name") == SECOND_PROJECT
        assert answer.get("scenario_name") == new
        listed = projects(client)
        assert new in listed[SECOND_PROJECT] and DEFAULT_SCENARIO not in listed[SECOND_PROJECT]
        assert DEFAULT_SCENARIO in listed[DEFAULT_PROJECT] and new not in listed[DEFAULT_PROJECT]
        assert client.call("GetScenarioStatus").get("scenario_name") == DEFAULT_SCENARIO
    finally:
        rename(client, "SCENARIO", DEFAULT_SCENARIO, project_name=SECOND_PROJECT, scenario_name=new)


def test_scenario_name_of_other_project_allowed(client, two_projects):
    """Scenario 이름 중복은 같은 Project 안에서만 본다: 다른 Project 에 있는 이름으로는 바꿀 수 있다."""
    new = "Only In A"
    try:
        rename(client, "SCENARIO", new)
        answer = rename(client, "SCENARIO", new, project_name=SECOND_PROJECT, scenario_name=DEFAULT_SCENARIO)
        assert answer.get("scenario_name") == new
    finally:
        rename(client, "SCENARIO", DEFAULT_SCENARIO, project_name=SECOND_PROJECT, scenario_name=new)
        rename(client, "SCENARIO", DEFAULT_SCENARIO, project_name=DEFAULT_PROJECT, scenario_name=new)


def test_current_scenario_of_other_project(client, two_projects):
    """선택되지 않은 Project 에 scenario_name 없이 요청하면 대상이 없으므로 ENTITY_NOT_FOUND 로 거절한다."""
    expect_error(lambda: rename(client, "SCENARIO", "X", project_name=SECOND_PROJECT), "ENTITY_NOT_FOUND")


def test_select_after_rename(client, two_projects):
    """이름을 바꾼 Project 의 Scenario 를 새 이름으로 선택할 수 있다."""
    new = f"{SECOND_PROJECT} Renamed"
    try:
        rename(client, "PROJECT", new, project_name=SECOND_PROJECT)
        answer = client.call("SelectScenario", project_name=new, scenario_name=DEFAULT_SCENARIO)
        assert answer.get("project_name") == new
    finally:
        client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)
        rename(client, "PROJECT", SECOND_PROJECT, project_name=new)
