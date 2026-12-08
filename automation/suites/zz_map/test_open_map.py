"""Map loading: OpenMap (0x01010003).

OpenMap replaces the open suite with a new untitled one, so this module lives in suites/zz_map/ to
be collected after the other suites, and every test reopens the fixture suite (conftest
DEFAULT_SUITE, DEFAULT_PROJECT / DEFAULT_SCENARIO) in its teardown.
The map opened is the one the fixture scenario uses, found in GetMapCatalog.
Ported from SimControl tools/openmap_check.py (MSVM-3116); rules from OpenMapRequest in
simulator.proto and AutomationApi.md 3.6 / 9.1.
"""

from __future__ import annotations

import time

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE
from common.helpers import expect_error, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


@pytest.fixture
def reopen_fixture_suite(client):
    """Reopens the fixture suite after the test, since OpenMap may have replaced it."""
    yield
    stop_scenario(client)
    client.call("OpenSuite", path=DEFAULT_SUITE.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


@pytest.fixture
def fixture_map(client, suite) -> str:
    """The GetMapCatalog name of the fixture project's map."""
    projects = client.call("GetScenarioStatus").get("suite", {}).get("projects", [])
    project = next((p for p in projects if p.get("name") == DEFAULT_PROJECT), None)
    if project is None:
        pytest.skip(f"project '{DEFAULT_PROJECT}' is not in the open suite")
    wanted = project.get("map_name", "")
    for item in client.call("GetMapCatalog").get("maps", []):
        if wanted in (item.get("name"), item.get("display_name")):
            return item["name"]
    pytest.skip(f"map '{wanted}' of the fixture project is not in GetMapCatalog")


def test_open_map(client, fixture_map, reopen_fixture_suite):
    """GetMapCatalog 의 맵을 열면 그 맵 이름으로 응답하고, 같은 맵을 다시 열면 바로(10초 이내) 응답한다."""
    with client.step("맵 열기 (준비 완료까지 대기)"):
        answer = client.call("OpenMap", map_name=fixture_map)
        assert answer.get("map_name") == fixture_map
        assert answer.get("project_name")

    with client.step("같은 맵 다시 열기"):
        start = time.time()
        again = client.call("OpenMap", map_name=fixture_map)
        assert again.get("map_name") == fixture_map
        # Already open with a project: nothing changes (simulator.proto OpenMapRequest).
        assert again.get("suite_name") == answer.get("suite_name")
        assert time.time() - start < 10.0


def test_open_map_named(client, fixture_map, reopen_fixture_suite):
    """이름을 주면 그 이름으로 새 Suite·Project·Scenario 를 만들고(열린 맵이어도), 같은 이름으로 다시 열면 그대로 둔다."""
    names = {"suite_name": "Named Suite", "project_name": "Named Project", "scenario_name": "Named Scenario"}
    with client.step("이름을 주고 열기"):
        answer = client.call("OpenMap", map_name=fixture_map, **names)
        for field, value in names.items():
            assert answer.get(field) == value, f"{field}: {answer.get(field)}"
        current = client.call("GetScenarioStatus")
        assert current.get("suite", {}).get("name") == names["suite_name"]
        assert current.get("scenario_name") == names["scenario_name"]

    with client.step("같은 이름으로 다시 열기"):
        start = time.time()
        again = client.call("OpenMap", map_name=fixture_map, **names)
        assert again.get("suite_name") == names["suite_name"]
        assert time.time() - start < 10.0


@pytest.mark.parametrize("field", ["suite_name", "project_name", "scenario_name"])
def test_open_map_bad_name(client, fixture_map, field):
    """이름 규칙을 어긴 {field} 는 맵을 열기 전에 MALFORMED_REQUEST 로 거절한다."""
    expect_error(lambda: client.call("OpenMap", map_name=fixture_map, **{field: "bad/name"}), "MALFORMED_REQUEST")


def test_open_unknown_map(client, suite, reopen_fixture_suite):
    """GetMapCatalog 에 없는 맵을 열면 MAP_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("OpenMap", map_name="__no_such_map__"), "MAP_NOT_FOUND")
