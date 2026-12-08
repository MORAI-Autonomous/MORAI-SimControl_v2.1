"""Suite loading: OpenSuite and SelectScenario (0x01050002-3) with the test suite in fixtures/."""

from __future__ import annotations

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO
from common.helpers import expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


def test_open_suite_selects_scenario(client, suite):
    """테스트 Suite 를 열고 시나리오를 선택하면, 상태 조회에 그 Suite·프로젝트·시나리오가 나오고 준비 완료(ready)다."""
    status = client.call("GetScenarioStatus")
    assert status.get("suite", {}).get("projects"), "the suite has no project"
    assert status.get("project_name") == DEFAULT_PROJECT
    assert status.get("scenario_name") == DEFAULT_SCENARIO
    assert status.get("ready") is True


def test_open_missing_suite(client, suite):
    """없는 Suite 파일을 열면 FILE_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("OpenSuite", path="D:/no/such/suite.msuite"), "FILE_NOT_FOUND")
